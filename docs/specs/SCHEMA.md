# Spec schema

Every file in `docs/specs/NNNN-slug.md` (except `TEMPLATE.md` and this file) begins with a
**YAML frontmatter** block validated by [`spec.schema.json`](./spec.schema.json), followed
by a **Markdown body** with a conventional set of sections.

## Frontmatter fields

| Field | Required | Type | Notes |
|---|---|---|---|
| `id` | ✔ | `SPEC-NNNN` | Zero-padded to 4 digits; must match the filename number. |
| `title` | ✔ | string | Short human title. |
| `short_title` | – | string | 1 to 40 characters, for places with little room such as the dashboard roadmap (SPEC-0638). Write it on one line, with no comment after it: that line is not part of the spec-review hash, so adding or changing it voids no review. |
| `status` | ✔ | enum | See lifecycle below. |
| `owner` | ✔ | string | Accountable person. |
| `created` | ✔ | date | `YYYY-MM-DD`. |
| `updated` | – | date | Last substantive edit. |
| `milestone` | – | string | Grouping/phase label the ledger sorts by (e.g. `M1: packaging`). |
| `kind` | – | enum | `feature` (default if absent), `epic`, `policy`, or `spike`. Drives kind-specific lint rules. |
| `parent` | – | `SPEC-NNNN` \| `<Project>/<id>` \| `none` | The epic this spec is a child of (see below). A bare id is an epic of the same repo; `<Project>/<id>` (`Meta-Tools/SPEC-0785`) is an epic in that project's repo ([SPEC-0807](./0807-a-child-idea-in-another-project-than-its-epic.md)). `none` records that it has no epic (SPEC-0677). Required on every spec except `kind: epic`, at every status: an absent or empty key is a lint error (SPEC-0707). |
| `tags` | – | string[] | Free-form (e.g. `ingest`, `reporting`, `infra`). |
| `depends_on` | – | `SPEC-NNNN[]` | Must land first. |
| `supersedes` | – | `SPEC-NNNN[]` | Decisions this replaces. |
| `superseded_by` | – | `SPEC-NNNN` | Required when `status: superseded`. |
| `source_idea` | – | string | The org idea's `:ID:`/`file:line`, set when the spec was scaffolded via `nw spec new --from-idea` (SPEC-0013). `none` records that no idea is behind it (SPEC-0677). Required at every status unless `source_request` is set: an absent or empty key is a lint error (SPEC-0707). `nw links check` lists missing and broken links. |
| `source_request` | – | string | The `REQ-` id of the public file, set when the spec is written from an idea that has `:REQ:` (SPEC-0535). The key is the provenance that travels with the repo. `source_idea` still names the private idea on the machine that holds it, and is not required beside this key; a spec with no local idea has no `source_idea` line, never `none` (SPEC-0707). |
| `size` | – | enum | **Human-only** (SPEC-0553): `xs`, `s`, `m` or `l`. Raises the campaign above `agentic.default_profile` (with `agentic.lean.tiers`); only the value in the spec as committed on the base branch when the campaign opens counts — agents must not write it. |
| `tone` | – | enum | **Human-only** (SPEC-0553): `cost-effective`, `high-end` or `critical`; as `size`. |

`additionalProperties` is `false` — unknown keys fail validation, so typos are caught.

## Lifecycle (status state machine)

```
        ┌──────────────────────── rejected
        │
draft → proposed → accepted → in-progress → done
                                              │
                                              └──→ superseded  (via a newer spec)
```

- **draft** — being written; not yet up for review.
- **proposed** — complete and awaiting a decision.
- **accepted** — decision made; approved to build, not started.
- **in-progress** — implementation underway.
- **done** — shipped; the body reflects what actually landed.
- **superseded** — a later spec replaced it. Set `superseded_by`. Keep the file — it is
  the historical record.
- **rejected** — decided against. Keep the file with a short rationale.

A spec is never deleted or silently rewritten once past `draft`; decisions are amended by
**superseding**, so the ledger stays a faithful timeline.

## Body sections

The body is prose (not schema-enforced) but should use these headings so specs read
consistently and the ledger can link to stable anchors:

- **Context** — the problem/motivation; what exists today.
- **Goals / Non-goals** — what success is, and explicitly what's out of scope.
- **Decision** — the chosen approach, stated plainly.
- **Design** — the how: modules, data shapes, interfaces, migrations.
- **Alternatives considered** — options weighed and why they lost.
- **Acceptance criteria** — objectively checkable statements that must be true to mark `done`.
- **Test plan** — *how* the acceptance criteria are proven: automated tests (what/where),
  manual steps, and the regression guard. Required for feature/behavior specs; a pure
  policy/doc spec may write "N/A — <reason>".
- **Rollout / migration** — steps, ordering, data moves.
- **Split remainders** — scope left out of this spec, `None.` when there is none (see below).
- **Definition of done** — the loop-closure checklist (see `AGENTS.md`). A spec is not
  `done` until its test plan has been executed and the spec reflects what shipped.
- **Open questions** — unresolved items (should be empty before `accepted`).

Use `[[SPEC-NNNN]]`-style references in prose by linking to the file:
`[SPEC-0001](./0001-package-refactor-and-xdg-layout.md)`.

## Picture blocks

A spec may carry the content of a picture as a fenced block with the info string `nw-picture`
holding YAML ([SPEC-0787](./0787-pictures-in-specs-step-1-the-block-in-the-spec.md)). It is
optional. It holds no looks: the dashboard decides them. Both linters, `nw spec lint`, the queue's
writer check and its accept step refuse a block with a problem.

````markdown
```nw-picture
part: Agent runs
pictures:
  - type: design change
    title: Each agent now gets its own /tmp, removed with the run
    inside: Agent runs
    parts:
      - {name: Launcher}
      - {name: Run wrapper, mark: changed, says: Starts the agent inside it, file: runproc.py}
      - {name: Private /tmp, mark: new, says: Puts the run's own folder in place of /tmp, file: private_tmp.py}
    links:
      - [Launcher, Run wrapper, starts]
      - [Run wrapper, Private /tmp, sets up]
```
````

A block with no picture is two lines, `part: Queue` and `picture: none`.

**Who writes and checks it.** In a project with a system map (see *System map*), the queue's spec
writer writes the block, the spec reviewer checks it, the implementer corrects it under As shipped
when what was built differs, and the conformance reviewer checks the result
([SPEC-0791](./0791-pictures-in-specs-step-4-agents-write-check-and.md)). This is on by default;
`pictures: false` in `_map.yaml` turns it off
([SPEC-0793](./0793-turn-pictures-on-by-default.md)). An exploring agent may add a sketch to an
idea.

**Format.** `part` (required) and exactly one of `picture: none` or `pictures` (a list of 1 or 2).
Every picture has `type` and `title`, plus the keys of its type:

| `type` | keys (required unless marked optional) |
|---|---|
| `design change` | `parts` (3 to 10 of `name`, optional `mark`, `says`, `file`); optional `links`, `inside` |
| `stored data` | `records` (2 to 8 of `name`, optional `where`, `fields`, `mark`); optional `links` |
| `order of events` | `actors` (2 to 4 names); `steps` (3 to 9, each `from`, `to`, `says` or `at`, `says`; optional `mark`) |

**Limits**, in characters unless said otherwise:

| Item | Limit |
|---|---|
| the whole block's content | 8000 |
| `part`, `inside`, a part, record or actor `name` | 1 to 40 |
| `title` | 1 to 70 |
| `says` (part or step) | 1 to 60 |
| `where`, one of `fields` | 1 to 60 |
| `fields` | at most 6 |
| `file` (a file or folder, or a file name) | 1 to 120 |
| `links` | at most 20, each `[from, to]` or `[from, to, label]` |
| link `label` | at most 4 words and 40 characters |

- `mark` is `new`, `changed` or `removed`.
- Both ends of a link name a part or record of the same picture and differ. A step's `from`, `to`
  and `at` name an actor of that picture, and `from` differs from `to`.
- Names are unique within a picture's `parts`, `records` or `actors`.
- Every text value is a single-line string. An unknown key is an error at every level.

**Where it stands.**

- **Spec:** anywhere in the body. At most one block outside an `As shipped` section and at most one
  inside it (`## As shipped` or `### As shipped`, a suffix such as a date allowed, up to the next
  heading of level 2 or 3). The one under As shipped is the effective one: it is how an implementer
  corrects a picture.
- **Idea:** a sketch in the `** Summary` of the entry, at most one. `nw idea summary --set` (or
  `nw idea explore --summary`) stores it when it is fenced with exactly three backticks. A sketch is
  never copied into a spec.
- A fence is found as in CommonMark (three or more backticks or tildes, indented at most three
  spaces, closed by the same character at least as long). A `nw-picture` fence inside another
  fence is an example and is ignored.

## Post-merge checks

A criterion that cannot be observed before merge may be marked
([SPEC-0675](./0675-optional-configurable-automatic-decisions-for.md)):
`- [ ] (post-merge) <criterion>. Check: <how to check it>` (`Check:` may be on an indented
continuation line; lint rejects a marked bullet without it). `AC<n>` is the 1-based position of a
task bullet in Acceptance criteria.

With `agentic.auto_decisions.accept_postmerge` on, the close step writes a `## Post-merge checks`
section and sets `done` with the box unticked. Only the queue and `nw spec postmerge` write its
lines:

- `- AC<n> — pending — <campaign id> — <how to check>`
- `- AC<n> — passed|failed <YYYY-MM-DD> — <campaign id> — <how to check> — evidence: <text>`

The exception to the done rule: an unticked box passes only if it has the marker and a `pending`
or `failed` line, and while such a line exists the Definition of done box starting "Acceptance
criteria" may stay unticked. A `passed` line needs a ticked box, the other two an unticked one.
Record a result with `nw spec postmerge SPEC-NNNN AC<n> --passed|--failed --evidence "…"`. A
`failed` line committed on the base branch files one `bug` idea
([SPEC-0818](./0818-a-follow-up-idea-must-never-block-earlier-or.md)); it holds no work.

**Command checks (SPEC-0858).** Use the command form whenever a command can decide the check, and
the agent form (any other `Check:` text) only when something must be looked at or judged. The queue
runs the command itself, without a shell or a model. The three forms, one trailing `.` allowed and
nothing after it:

- ``Check: command `<command line>` expects exit <N>``
- ``Check: command `<command line>` expects output contains `<text>` ``
- ``Check: command `<command line>` expects value `<path>` equals `<value>` `` (`<path>`: dot-separated
  keys and list indexes into the JSON printed on stdout; `<value>`: JSON, else a string)

The allowed commands: `git log`, `git show`, `git diff`, `git status`, `git merge-base`,
`nw campaign show`, `nw campaign list`, `nw campaign export --stdout`, `nw queue list`,
`nw queue events`, `nw idea show`, `nw idea list`, `nw spec lint`, `nw workers list`, `nw doctor`,
`journalctl --user`, `systemctl --user status`, `uv run pytest tests/…` and
`uv run pytest -q tests/…`. Options that write, delete or follow are refused.

- Use a command only when "not happened yet" shows as no data and not as a mismatch: a command
  that prints nothing or `-- No entries --` until there is something to judge (a filtered journal
  query, or `nw queue events --text` with `--type`), or a `value` form whose path is missing until
  then. `nw queue events` without `--text` prints a JSON document even with no events, so do not
  use `output contains` on it.
- Use `expects exit N` only when the exit code itself answers the question and nothing has to happen
  first (for example a test run of the merged code), never for a query that exits 0 with nothing
  found.
- The start of the command's output is committed with the result, so the command must not print
  secrets.

**Work never waits on a follow-up** (SPEC-0818). No spec makes its start, a criterion, a Test plan
step or a `(needs: …)` note depend on another spec's open post-merge check, unless the human asked
for that in their own words. Lint reports the clear cases: a sentence that names another spec with
an open check, with its `AC<n>` or the words `post-merge check`, and a condition such as `only
after` or `once … passes`. It is an error for a new or changed `draft`, `proposed`, `accepted` or
`in-progress` spec, else a warning.

## Split remainders

`## Split remainders` declares scope that was left out of a spec, in a form code can read
([SPEC-0665](./0665-split-scope-silently-disappears-when-the-queue-s.md)). The section is either
the single line `None.` or one bullet per remainder; indented lines continue a bullet, and no
other text is allowed. A spec without the section has no remainders. A spec written by the queue
writer must carry the section ([SPEC-0746](./0746-queue-writers-declare-split-remainders.md)); the
linter's reading of a spec without it is unchanged.

| Line | Meaning | Written by |
|---|---|---|
| `- TITLE — SCOPE` | unfiled | writer or human |
| `- IDEA-NNN — TITLE — SCOPE` | tracked by an idea | writer or human |
| `- SPEC-NNNN — TITLE` | tracked by a spec | writer or human |
| `- dropped: REASON — TITLE` | will not be built | human only |
| `- deferred: IDEA-NNN — REASON` | tracked, no longer part of this epic's plan | human only |

The separator is ` — ` and a TITLE cannot contain it. Unfiled and idea lines split at the first
separators, `dropped:` at the last. A `(project: Name)` note is part of SCOPE. Two lines with the
same title (ignoring case and spacing) are an error.

A remainder is **accounted** when it is `dropped:` or `deferred:`, or when its spec (for an idea:
every spec with that `source_idea`, at least one) is `done`, `rejected`, or `superseded` with
settled successors. The remainders of the specs a line leads to are accounted too. A `superseded`
spec's line is carried by a successor that repeats its reference or title; otherwise it still
counts. Unfiled and malformed lines are always open.

**Who drops or defers, and where.** Only a human writes `dropped:` or `deferred:`. A human may make
that edit in an accepted or `done` spec on the base branch without superseding it. Inside a
campaign's worktree it is a governing change like any other body edit and the close step refuses
it; the same applies to a tool rewriting a remainder line of a spec with a live campaign. An idea
finished in another repo or without a spec is closed with `deferred: IDEA-NNN — done in <where>`.

**Epics.** An epic cannot be `done` while it or a `parent:` child has an open remainder, or while a
*Breakdown / sub-specs* box is unticked. The ledger rollup, `nw spec verify` (`epic_remainders`),
the next hint and the Roadmap report the open scope.

## System map

`docs/specs/map/` describes a project's parts ([SPEC-0788](./0788-pictures-in-specs-step-2-nightwright-s-system-map.md)).
A project without the folder is not checked. `_map.yaml` says which files the map is about:

```yaml
title: "nightwright: the main parts"   # optional
pictures: true                         # optional boolean, default true: agents write pictures
covers:                                # non-empty; nothing else is judged
  - src/**
rows:                                  # optional: where the drawing's boxes stand
  system:                              # the whole system; else the name of the part whose inside
    - [Command line, ~, Dashboard]     # a row of 1 to 4 places: an entry's name, or ~ for empty
quiet:                                 # optional: `uses` [from, to] drawn only on selection
  - [Dashboard, Queue]
```

`rows` and `quiet` change only how the dashboard draws the map
([SPEC-0805](./0805-system-map-place-the-boxes-as-in-the-approved.md)). A view with rows places
place `j` of row `i` in column `j`, row `i`, from the left. A row with nothing to draw leaves no gap,
an entry the rows do not name follows below (four in a row at most), and a name the view does not
draw leaves its place empty. A view without rows is placed automatically. A view keyed by an entry
with nothing inside it is ignored. A `quiet` use has no arrow until one of its two entries is
selected; selecting moves no box. Picture blocks take neither key.

`pictures` is on by default: the prompts of the spec writer, spec reviewer, implementer and
conformance reviewer hold the picture rules
([SPEC-0791](./0791-pictures-in-specs-step-4-agents-write-check-and.md),
[SPEC-0793](./0793-turn-pictures-on-by-default.md)) unless the key says `false`, which turns it off.
Any other value than `true` or `false`, an empty one included, is a format problem and counts as
off.

Every other `*.yaml` file in the folder, except `_records.yaml`, is one entry; unknown keys are errors:

```yaml
name: Run wrapper                      # 1 to 40 characters, unique
does: Keeps the agent alive            # 1 to 80 characters
in: Agent runs                         # optional: inside that main part (one level only)
kind: part                             # optional: part (default), store or outside
uses:                                  # optional: entry name -> label of at most 4 words, or ""
  Private /tmp: sets up
owns:                                  # patterns; a part needs them unless entries are `in` it
  - src/nightwright/agentic/runproc.py
```

Patterns have the syntax of a gate's `paths` (`*`, `?`, `**`, a trailing `/`), always anchored at
the repo root. The check (`nw spec map`, `python3 tools/system_map.py`, `python3 tools/spec_lint.py`
unless `--no-map`) judges the working tree against the merge base and fails only on:

- a format problem, or `uses` / `in` naming no entry, when a file of the map changed (or there is
  no base). For `rows` and `quiet` these are: `rows` is not a mapping of views to lists of rows; a
  place is neither a name nor empty; a row has more than 4 places; a view or a place names no entry;
  a name stands twice in one view (the first counts); `quiet` is not a list of pairs of names, or a
  pair matches no `uses` of its `from`;
- an `owns` pattern matching no file, when it matched one at the base or the entry did not list it
  there;
- a new folder under `covers` with no placed file (the topmost one is named);
- a new file of 400 or more lines under `covers` that no entry owns (not binary files).

Anything else only warns, and smaller new files are listed as not placed yet. `--unplaced` lists
every unplaced file.

`_records.yaml`, optional, lists the kinds of records the project stores and how they relate; the
dashboard draws it on the map's "Stored data" tab
([SPEC-0808](./0808-stored-data-view-of-the-whole-system.md)). It is no entry. Unknown keys, at the
top and in a record, are problems:

```yaml
title: "nightwright: what is stored"   # optional, 1 to 70 characters
says: Records live in plain files.     # optional, 1 to 120 characters
records:                               # 1 to 24
  - name: Idea                         # 1 to 40 characters, unique
    where: ideas file (org)            # optional, 1 to 60
    fields: [title and summary]        # optional, at most 6 of 1 to 60; plain words
links:                                 # optional, at most 40: [from, to] or [from, to, label]
  - [Idea, Spec, becomes]              # two different records; label: at most 4 words, 40 characters
rows:                                  # optional: where the boxes stand
  - [Idea, Spec, ~]                    # a row of at most 4 places: a record's name or ~
```

It has no `mark`: the list says what exists. Its problems fail or warn as those of the other map
files do. Keep it true when a kind of record, its place, what it holds or how records relate changes.


## Kinds

`kind` selects which rules apply (introduced in [SPEC-0003](./0003-epic-and-subspec-model.md)):

- **feature** (default) — a behavior/code change. Requires a real Test plan.
- **epic** — an umbrella over many child specs (see below). Requires an integration-level
  Test plan; a `done` epic requires all its children `done`, `superseded` or `rejected`, and
  not all `rejected` (SPEC-0644).
- **policy** — a process/doc decision (like [SPEC-0000](./0000-how-we-write-specs.md)). May
  use `N/A — <reason>` for the Test plan.
- **spike** — throwaway research/exploration. May use `N/A`.

## Epics & sub-specs

A large feature is modeled as an **epic** plus **child** specs:

- The epic sets `kind: epic` and is authxxed from `TEMPLATE-epic.md` (adds *Architecture /
  cross-cutting design*, *Breakdown / sub-specs*, and an integration *Test plan*).
- Each child is a normal spec that sets `parent: SPEC-NNNN` pointing at the epic. `parent`
  is the **single source of truth** for hierarchy — the tree is derived from it, never a
  hand-maintained `children` list.
- Ids stay flat and sequential (no `SPEC-0003.1`, no per-epic subdirectories).
- **Epic in another project** ([SPEC-0807](./0807-a-child-idea-in-another-project-than-its-epic.md)):
  the child's `parent` is `<Project>/<id>`. The idea's `:EPIC:` stays a bare id; it means the epic
  of that id whose Breakdown names the idea, else the idea's own project's, else `Meta-Tools`'s.
  The queue's spec writer finds it and writes the value. A linter sees one checkout, so it checks
  only the form, and never counts such a child under a local epic of the same number.
- **Children in other repos** ([SPEC-0813](./0813-count-children-in-other-repos-when-an-epic-closes.md)):
  the done rule and the ledger rollup of `tools/spec_lint.py` also read the main working tree of
  every other registered project (this needs `nightwright` importable and the checkout to be a
  registered project). `nw spec verify`, the campaign close audit, the next hints and the
  dashboard tallies count other-repo children and remainders too
  ([SPEC-0819](./0819-count-other-repo-children-in-verify-next-hints.md)); verify and the close
  audit fail a `done` epic on an unfinished one or an open remainder, whether or not the change
  closes it; verify warns (`epic_repos`) about what it could not read, and a failing close audit
  names it; and an idea's `:SPEC:` is looked up in the specs of the idea's own project.
  - *Done rule:* an unfinished other-repo child and an open split remainder from another repo count,
    named `<Project>/<id>`, and `every child was rejected` is judged over all repos. They are errors
    only in the change that closes the epic (the merge base has no `done` status for it) and
    warnings otherwise, also without a merge base. A judgement over local children alone is always
    an error. For a project that cannot be read, its committed ledger line stands in for its
    children in `every child was rejected`.
  - *Warnings:* a closing change says when the other repos could not be consulted, and which project
    with a committed line was not read. An unreadable project is named when any epic is `done`.
  - *Ledger:* under the epic, after its local children, one line per other project with a child, in
    project-name order, holding ids, statuses and counts and no titles:
    `  - _In boardwright:_ 1/2 done · 1 rejected · 1 remainders open — SPEC-0012 (done), …`.
    The freshness check ignores these lines. `--write-ledger` replaces them only for a project it
    read and keeps the committed line of every other one.
- **Recorded at creation** ([SPEC-0726](./0726-adding-a-campaign-whose-spec-has-no-idea-or-epic.md),
  [SPEC-0730](./0730-links-set-at-creation-and-enforced.md)): `nw queue add`,
  `nw spec new --from-idea` and `nw spec reserve --from-idea` refuse an item created on or after
  2026-12-28 whose epic is missing, unknown or conflicting. `--set-epic ID` or `--no-epic` writes
  the idea's missing `:EPIC:`. Older items only warn. A conflict
  the linters would report on the new spec is refused at any age (below).
- The linter enforces: `parent` resolves to a spec whose `kind` is `epic`, and an epic
  can't be `done` while any child is unfinished, a Breakdown box is unticked or a split
  remainder is open (see *Split remainders*). A child is finished when it is `done`,
  `superseded` or `rejected`, but an epic whose children were all `rejected` can't be `done`
  either. The ledger counts rejected children apart from delivered ones (SPEC-0644).
- The *Breakdown / sub-specs* boxes are author-ticked: no code reads a child's status into
  them, so an unticked box still blocks. When closing, tick the line of a rejected child and
  write "rejected" on it.

## Conflicting links

Both linters report two conflicts, read from spec files only
([SPEC-0738](./0738-conflicting-links-reported-by-spec-lint-and-nw.md)):

- **parent against Breakdown:** a spec that is not an epic names IDEA-N in `source_idea` and P in
  `parent` (`none` included), and the Breakdown of an epic other than P names IDEA-N.
- **two epics:** the Breakdowns of two or more epics name IDEA-N.

"Names" means an `existing IDEA-N` Breakdown bullet; a bare mention does not count. Ids are compared
without case or zero padding. The fix is to correct `parent:` or remove the Breakdown line.

`tools/spec_lint.py` compares the working tree (uncommitted and untracked files included) with the
merge base of HEAD and whichever of `origin/HEAD`, `origin/main` and `main` resolve; `--base REF`
names another, and fails when REF does not resolve. A finding is an **error** when a spec involved
(the child or an epic) is new or changed, else a **warning**, which does not change the exit code.
Without a base (no git, no repository, no ref) every conflict warns.

- **New:** the merge base has no file at the spec's path. A new child whose `source_idea` and
  `parent` both equal those of a spec at the merge base does not count as new, because split parts
  and successors copy them.
- **Changed:** the text differs once the front matter keys `status`, `updated`, `superseded_by`,
  `short_title`, `size` and `tone`, checkbox ticks, `### Test record`, `### As shipped`, the Clock
  Log, post-merge lines and ids stamped on unfiled split remainder lines are ignored. Adding a link
  key is a change.

In the outbox (`nw spec lint`, `spec_lint --outbox`) the code is `link-conflict`, over one project
directory. It is an error when a spec involved was `created` on or after 2026-12-28, else a warning;
an undated spec is old. A linted file gets the conflicts it is involved in. `nw spec export` does not
run this check.

`nw queue add` of an idea, `nw spec new --from-idea` and `nw spec reserve --from-idea` refuse an idea
of any age whose spec would fail on one of these conflicts.

Ids of ideas can be reused and the linters compare ids only, so a new spec or epic that uses a reused
id can conflict with an old one.

## Outbound specs

Portable specs that nightwright file-drops into other repos live outside this directory, in the
data-dir outbox (`<data_dir>/outbox/<project>/<PROJ>-NNNN-slug.md`, SPEC-0015 / SPEC-0021), and
are **not** validated by `spec.schema.json` or `tools/spec_lint.py`. Their frontmatter is
open-ended (extra keys such as `target_repo`, `target_spec_path`, `outcome`, `scope_paths` are
legitimate): required are `id` (`PROJ-NNNN`, number = filename number, prefix = project code),
`title`, `status`, `owner`, `created`, `target_project` (= the project directory). `status` is
the internal set plus `shipped` (set on specs pulled back from the target repo). The body needs
Context, Decision, Acceptance criteria, Test plan and Definition of done.

As for internal specs, `source_idea` is required unless `source_request` is set and `parent` is
required unless `kind: epic`; `none` is a value. A missing one is the error `link-keys`, so a
non-forced export refuses the spec (SPEC-0707).

`nw spec lint [OUTBOUND_ID ...] [--project P] [--json] [--strict]` is the validator
(SPEC-0561): run it before `nw spec export`. Errors exit 1; warnings (missing outcome signal,
dangling references, no Design section) only with `--strict`. `python3 tools/spec_lint.py
--outbox PATH` runs the same code without config (nw-native scheme only).

## The ledger is generated

`docs/LEDGER.md`'s spec index (Epics rollup + Active/Done/Superseded tables) is **generated
from frontmatter** between its `<!-- specs:begin -->` / `<!-- specs:end -->` markers:

```bash
python3 tools/spec_lint.py --write-ledger   # regenerate the block
python3 tools/spec_lint.py                  # verify it's current (fails if stale)
```

Don't hand-edit the generated block; edit spec frontmatter and regenerate. The hand-written
header and Milestones section around the markers are preserved.
