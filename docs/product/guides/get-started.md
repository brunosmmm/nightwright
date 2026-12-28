# Get started

This page takes you from nothing to your first pull request built by the loop. Plan for about
an hour the first time. The loop works in its own branch and worktree (a separate checkout), so it
never touches your working copy, and under the setting used here **you** merge the result.

## Before you begin

- **git**, and a repository with an automated test command and a GitHub remote named `origin`
  (the `pr` policy used here pushes to it). The example below uses a Python project in
  `~/src/acme`, on a branch `main`, tested with `uv run pytest -q`; any command that exits non-zero
  on failure works.
- **[uv](https://docs.astral.sh/uv/)**, to install nightwright.
- **The `claude` CLI**, installed and signed in. The loop runs it headless (`claude -p`).
- **`gh`, the GitHub CLI**, signed in with `gh auth login`. Needed only because this page opens
  a pull request.

The agents that change your code (such as the implementer) run with
`permission_mode: bypassPermissions` by default, so they can run any command as your user without
asking. `agents.permission_mode` in `.nw/project.yaml` accepts `dontAsk` or `acceptEdits` for
them instead. Reviewers are read-only and do not use this setting.

## 1. Install

```bash
git clone https://github.com/brunosmmm/nightwright.git && cd nightwright
uv sync
uv tool install --editable .
nw doctor --fix-hints
```

Install it editable (the `.` is the current directory), so a later `git pull` updates it.
`nw doctor` checks your tools and config without changing anything and prints the fix for each
problem. It warns about `agentic.prices` until prices are set; that matters only for launching the
conductor or a steward (both optional, see the end of this page). If `nw --help` talks about static
sites, you have a different tool also named `nw`.

Create the two folders the next steps use:

```bash
mkdir -p ~/.config/nightwright ~/org
```

Then create `~/.config/nightwright/config.yaml` with where your ideas live and your timezone:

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
command, which is only `echo "replace with your test command"`, so that these keys read:

```yaml
gates:
  - name: tests
    cmd: uv run pytest -q
    required: true
merge:
  policy: pr
```

A **gate** is a command the loop runs on every change. It passes when it exits with code 0. The
policy `pr` means the loop opens a pull request instead of merging. You commit this file together
with your first spec, at the end of the next step, because campaigns read it from your main branch.

## 3. Write your first spec

A **spec** is a short document saying what to build and how to check it. Capture an idea, then
turn it into a spec:

```bash
nw idea capture "Add a --version flag to the CLI" --project Acme
nw spec new --from-idea IDEA-001
```

The second command prints the spec's id (here `ACME-0001`) and the path of a draft in
nightwright's data directory. Open that file. Keep the front matter (the lines between the two
`---`), and replace everything below it with this:

```markdown
## Context
`acme` cannot say which version is installed.

## Decision
Add `--version` to the CLI entry point. It prints the package version and exits 0.

## Acceptance criteria
- [ ] I can run `acme --version` and read the version from the package metadata; it exits 0.

## Test plan
- `tests/test_cli.py::test_version` runs the entry point with `--version` and checks the output.

## Definition of done
- [ ] Acceptance criteria all met.
- [ ] Test plan executed; the tests pass.
```

In the front matter, change `status: draft` to `status: accepted`.
[Write a spec](../ideas/index.md) explains what makes a spec buildable. Then check the file and
have it reviewed:

```bash
nw spec lint ACME-0001
nw spec review ACME-0001
```

If the review answers `revise`, change the spec as its findings say and review it again. When it
answers `approve`, copy the spec into your repo:

```bash
nw spec export ACME-0001
```

Commit the config and the copy to your main branch and push it. With the `pr` policy a campaign
starts from `origin/main`, so what you have not pushed is not there:

```bash
cd ~/src/acme
git add .nw/project.yaml docs/specs
git commit -m "Add the nightwright config and the first spec"
git push origin main
```

## 4. Queue it and watch

The first command is a dry run that shows what would be queued; the second queues it:

```bash
nw queue add ACME-0001
nw queue add ACME-0001 --yes
nw queue run --detach
nw queue watch
```

You will see the campaign (the spec's trip through the loop) implement, run your gates, get
reviewed, rebase and close. This prints every step it took (`CAMPAIGN` is the id `queue add`
printed):

```bash
nw campaign log CAMPAIGN
```

### In the browser

The dashboard shows the same, and the questions that wait for you. On a system with systemd,
install it as a user service:

```bash
nw dashboard install
```

Elsewhere, run it in a terminal of its own and leave it running:

```bash
nw serve --dashboard
```

Then open <http://127.0.0.1:8791>.

## 5. What you should get

The campaign ends in state **HANDED_OFF**: a pull request is open on GitHub. Read it, and merge it
yourself. Then pull the result and check the spec:

```bash
cd ~/src/acme
git pull
nw spec verify ACME-0001
```

If something goes wrong the campaign **parks**: it stops and waits for you. See
[When it stops](../loop/operate.md). Details of what just happened are in
[How it works](../loop/index.md).

Next: more specs, [Lean mode](../loop/lean.md) (later), and, when you run several projects, the
optional conductor described in the reference. Launching the conductor (or a steward) needs
`agentic.conductor.prices` in `config.yaml`, for example
`claude-: {input: 3, output: 15}`.
