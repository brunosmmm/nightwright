---
id: SPEC-0849
title: "An idea without a project is not nw's own work"
short_title: "No project is not nw"
status: proposed
owner: user
created: 2026-12-28
source_idea: IDEA-2065
parent: SPEC-0844
kind: feature
---

## Context

An idea with no `:PROJECT:` is treated as nw's own (`Meta-Tools`). `specs.promote_idea`
(`project is None` means internal), `spec_scope.idea_project`, `queue.idea_queue_project` and
`nw spec reserve --from-idea` all fall back to it, so the spec of an outside user's idea is written
into nw's checkout. The pages disagree: the ideas page shows "(no project)", while the queue and the
roadmap show `Meta-Tools`.

`nw spec check-numbers` without `--specs-dir` reads nw's specs directory even when it is run inside
another project's checkout.

```nw-picture
part: Ideas and specs
picture: none
```

## Goals / Non-goals

**Goals**
- No spec or campaign is made from an idea without a project unless the user chose a project.
- The ideas page, the queue and the roadmap give the same project, or "no project", for an idea.
- Existing project-less ideas keep working, and none is rewritten on its own.
- `nw spec check-numbers` checks the project it is run in.

**Non-goals**
- Hiding nw's own work (IDEA-2064).
- Asking for a project when an idea is captured, an interactive prompt, or a project picker on the
  dashboard.
- Campaign states and spec files with no `project`: they are old records of nw's own store and keep
  meaning `Meta-Tools`.
- The directory that `nw spec reserve` without `--from-idea` allocates from.

## Decision

An idea has **no project** when its `:PROJECT:` is empty and no internal spec or campaign has been
made from it. Every page shows it as such. Making work from it (promote, reserve, queue add) needs a
project: one named in the command, else the new `default_project` setting, else the command refuses
and says how to set one. The project used is written onto the idea and reported. Nothing picks
`Meta-Tools` unless the user named it, with `--project`, `--target`, `--internal`, `:PROJECT:` or
`default_project`. `check-numbers` checks the registered project whose checkout it is run in.

## Design

### One rule

`spec_scope.idea_project(task)` returns:

1. `:PROJECT:` when set;
2. else `Meta-Tools` when the idea has a `:SPEC:` starting `SPEC-` or a `:CAMPAIGN:` (work was
   already made from it as nw's, so it stays where it is, and nothing is written);
3. else `""`, meaning no project.

`is_internal_idea` follows from it. `owns_idea` keeps its second path: an nw spec that names the
idea in `source_idea` still claims it.

Every place that reads an idea's project uses this function instead of its own `or Meta-Tools`:

- `ideas_board.build_board`: the spec-link `internal` flag, `project_key`, and the project field that
  `ideas_build` sends to the page. An idea under rule 2 is grouped under `Meta-Tools`, one under
  rule 3 under "(no project)".
- `agentic/roadmap_view.py`: the row of a rule-3 idea has an empty project, shows "no project" on the
  page and in the text output, and is not listed or counted under `Meta-Tools`.
- `agentic/orders.py`: the places that read an idea's `:PROJECT:` with a `Meta-Tools` fallback.
- `queue.suggest`: a rule-3 row has an empty project. Without a usable `default_project` it gets the
  reason code `no-project` ("idea has no project") and `next` is
  `nw idea project IDEA-N --set NAME`.

Looking an epic up by its bare id is not choosing a project. The callers that pass an idea's project
only to find its `:EPIC:` or Breakdown epic (`identity.py`, `links_repair.py`, `specs._idea_parent`)
pass `idea_project(task) or INTERNAL_PROJECT`, so a project-less idea's epic link still resolves.
Messages that print an idea's project print "no project" for `""`.

### Default project

`default_project` in `config.yaml`, default empty, added to the config defaults and documented
beside the other keys. A value that is not in `registered_projects(cfg)` is refused when it would be
used, with an error that names the key and the value. It is used only by the commands below, never to
display an idea.

One helper in `spec_scope` gives the project for new work: the named project, else
`idea_project(task)`, else `default_project`, else a `ValueError`:

> IDEA-N has no project. Set one with `nw idea project IDEA-N --set NAME`, name it in the command,
> or set `default_project` in config.yaml.

The "name it in the command" part names the command's own option (`--target` / `--internal`,
`--project`).

### Commands

- **`promote_idea`** (`nw spec new --from-idea`): `target`, else the helper. `--internal` is an
  explicit choice of `Meta-Tools`. When `:PROJECT:` was empty, the project used is written to the
  idea after the scaffold succeeds, and a line says so and where it came from. A refusal, including
  "no outbound target", writes nothing and reserves no number. The CLI's "routed" line uses the
  project that was actually used.
- **`nw spec reserve --from-idea`**: the helper, before a number is allocated. It writes `:PROJECT:`
  as above when it was empty. An idea whose project is set behaves as today.
- **`nw queue add IDEA-N`**: `idea_queue_project(cfg, task)` returns `idea_project(task)` or
  `default_project`; `plan_add_idea` refuses as above when both are empty. The plan says when the
  project came from `default_project`, and the dashboard's confirmation shows that line too. Apply
  writes `:PROJECT:` when it was empty, including when `--project` named it. A dry run writes
  nothing. A refusal from the dashboard's add action is shown as other refusals are.
- **Roadmap add action** (`roadmap_map.py`): not offered for an idea whose queue project is empty.

### `check-numbers`

Without `--specs-dir`, `spec_check_numbers_cmd` asks
`spec_scope.project_checkout_for_cwd(cfg, Path.cwd())`. On a match it checks `<toplevel>/docs/specs`
(main or linked worktree), prints the directory it checked (`--json` adds `specs_dir`), and its
renumber hint is `nw spec reserve --specs-dir <dir>`. A project without that directory reports no
collisions and names the directory. With no match (nw's checkout, an unregistered checkout, no git)
it behaves as today.

### Existing project-less ideas

Surveyed on 2026-12-28: 19 of 2083 ideas have no `:PROJECT:`, and none has a `:SPEC:` or
`:CAMPAIGN:`, so all fall under rule 3. None is edited.

| Ideas | State | Handling |
|---|---|---|
| IDEA-437 (`wt mailbox show`), IDEA-555 (conductor-launch refusal) | IDEA | Stay "no project"; asked for one when promoted or queued |
| IDEA-717, 718, 719, 720, 721, 722 (pipeline A3 to C1) | INCUBATE | Same |
| IDEA-367, 368, 369, 370, 371, 932, 933, 934, 1106, 1177, 1668 | DROPPED (archive) | Closed; left as they are |

The eight open ones read as nw work. The owner can assign them with
`nw idea project IDEA-N --set Meta-Tools`, or set `default_project: Meta-Tools`.

### Existing tests

Tests that promote or queue a project-less idea and expect `Meta-Tools` give the idea a project or
set `default_project` in their config (a shared fixture may do it). Tests of the refusal leave it
unset.

## Alternatives considered

- **Apply `default_project` when displaying too.** Changing the setting would move ideas between
  projects with nothing recorded.
- **Write `Meta-Tools` onto the existing project-less ideas.** That is the silent reassignment the
  idea rules out.
- **Prompt for a project.** Agents and runners call these commands with no terminal.

## Acceptance criteria

- [ ] `idea_project` gives `:PROJECT:`; `Meta-Tools` for a project-less idea with a `SPEC-` `:SPEC:`
      or a `:CAMPAIGN:`; and `""` otherwise.
- [ ] With `default_project` unset, `nw spec new --from-idea`, `nw spec reserve --from-idea` and
      `nw queue add` on a project-less idea exit non-zero with the message above, and leave the
      specs directory, the reservations, the campaign store and the idea unchanged.
- [ ] With `default_project` naming an outbound project, promoting a project-less idea writes an
      outbound spec there, writes `:PROJECT:`, and says it used the default; nothing is written in
      nw's specs directory.
- [ ] With `default_project: Meta-Tools`, or with `--internal`, the spec is internal and the idea
      gets `:PROJECT: Meta-Tools`.
- [ ] A `default_project` that is not registered is refused by name, with nothing written.
- [ ] `nw queue add` of a project-less idea with `--project`, or with a default, opens a campaign of
      that project and writes `:PROJECT:`; its dry run writes nothing.
- [ ] For a project-less idea with no work, the ideas page data says "(no project)", the roadmap
      shows no project and offers no add action without a default, and the suggest row has an empty
      project and the `no-project` reason. None of them says `Meta-Tools`.
- [ ] For a project-less idea with a `SPEC-` `:SPEC:`, the ideas page data and the roadmap both say
      `Meta-Tools`, and the idea is not edited.
- [ ] A project-less idea's `:EPIC:` naming an nw epic still resolves to that epic.
- [ ] `nw spec check-numbers` run in a registered project's checkout or linked worktree reports that
      project's collisions and not nw's; run in nw's checkout it behaves as before.

## Test plan

- **Automated tests:** new `tests/test_idea_no_project.py` with
  `pytestmark = pytest.mark.fast`, in an isolated config, ideas file and temporary git repositories:
  the rule's three cases; each command's refusal and its "nothing changed" state; the default
  (outbound, `Meta-Tools`, unregistered) and `--internal`; queue add with `--project`, with a default
  and as a dry run; ideas board data, roadmap rows and add action, and suggest rows for both kinds of
  project-less idea; epic resolution; `check-numbers` from a second project's checkout and linked
  worktree, with a collision in that project only.
- **Existing tests:** run `tests/test_promote.py`, `tests/test_promote_guard.py`,
  `tests/test_spec_scope.py` and `tests/test_spec_numbers.py`, and any other test file changed for
  the new rule.
- **Tiers:** `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** ideas with a `:PROJECT:` are covered by the existing tests above and the
  project's gates.
- **Manual verification:** none.

## Rollout / migration

No data is moved. After merge, promoting or queueing a project-less idea refuses until a project is
set. An owner who wants the old routing sets `default_project: Meta-Tools`; the implementation does
not edit anyone's config.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; the named tests pass and the project's gates pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
