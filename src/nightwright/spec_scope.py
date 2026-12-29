"""Spec ids are per project (SPEC-0327): a bare `SPEC-NNNN` of another project's repo must never
resolve against wt's own `docs/specs`. Small helpers shared by reconcile, the queue and the spec CLI.
"""
from __future__ import annotations

import os
from pathlib import Path

from .spec_links import link_value
from .rules import INTERNAL_PROJECT

SPEC_DIR_REL = "docs/specs"      # the fixed per-repo convention (spec_review.py, campaign spec paths)


def idea_project(task) -> str:
    """The idea's project (SPEC-0849): its `:PROJECT:`; else `INTERNAL_PROJECT` when work was
    already made from it as wt's (a `SPEC-` `:SPEC:` or a `:CAMPAIGN:`); else `""`, no project."""
    props = task.properties
    if named := (props.get("PROJECT") or "").strip():
        return named
    if is_bare_spec_id(props.get("SPEC")) or (props.get("CAMPAIGN") or "").strip():
        return INTERNAL_PROJECT
    return ""


def idea_namespace(task) -> str:
    """The namespace a bare id written on the idea resolves in: looking one up is not choosing a
    project, so no project means `INTERNAL_PROJECT` here."""
    return idea_project(task) or INTERNAL_PROJECT


def default_project(cfg) -> str:
    """The `default_project` config key, `""` when unset. ValueError when it names no registered
    project. Only the choice of a project for new work reads it, never a display."""
    name = str(cfg.get("default_project") or "").strip()
    if not name:
        return ""
    from .rules import registered_projects
    if name not in registered_projects(cfg):
        raise ValueError(f"`default_project` in config.yaml is {name!r}, which is not a registered "
                         f"project (see `nw projects`)")
    return name


def no_project_error(idea_id, option=None) -> ValueError:
    """The refusal for new work on an idea with no project; `option` is how the command names one
    (None: the command cannot)."""
    named = f"name it in the command ({option}), " if option else ""
    return ValueError(f"{idea_id} has no project. Set one with `nw idea project {idea_id} --set "
                      f"NAME`, {named}or set `default_project` in config.yaml.")


def work_project(cfg, task, named=None, *, option=None) -> tuple[str, str]:
    """`(project, source)` for new work from the idea: `named`, else `idea_project`, else
    `default_project`; `source` is "named", "idea" or "default". ValueError when there is none."""
    if named:
        return named, "named"
    if project := idea_project(task):
        return project, "idea"
    if project := default_project(cfg):
        return project, "default"
    raise no_project_error(task.id, option)


def reserve_project(cfg, task, specs_dir) -> tuple[str, str]:
    """`(project, where it came from)` of `nw spec reserve --from-idea` (SPEC-0849): the idea's,
    else the project holding `specs_dir`, else `default_project`. Without `specs_dir` the number
    is wt's own, so a project other than `INTERNAL_PROJECT` that the idea did not name is
    refused."""
    if project := idea_project(task):
        source = "where its work already is"
    elif specs_dir and (project := project_holding(cfg, specs_dir)):
        source = "the project of --specs-dir"
    elif project := default_project(cfg):
        source = "from `default_project` in config.yaml"
    else:
        raise no_project_error(task.id)
    named = (task.properties.get("PROJECT") or "").strip()
    if not specs_dir and not named and project != INTERNAL_PROJECT:
        raise ValueError(f"{task.id} would be of project {project} ({source}), but without "
                         f"`--specs-dir` the number comes from nightwright's own specs directory. Pass "
                         f"`--specs-dir` with {project}'s spec directory, or set the idea's "
                         f"project with `nw idea project {task.id} --set NAME`.")
    return project, source


def project_holding(cfg, path) -> str | None:
    """The registered project whose checkout or linked worktree holds `path` (which may not exist
    yet); wt's own repository is `INTERNAL_PROJECT`. None when neither."""
    from . import specs as SP

    at = Path(path).expanduser().resolve()
    while not at.is_dir() and at != at.parent:
        at = at.parent
    if found := project_checkout_for_cwd(cfg, at):
        return found[0]
    cur = SP._git_checkout(at)
    try:
        own = SP._git_checkout(SP._specs_dir(cfg))
    except (ValueError, OSError):    # no internal specs directory configured
        own = None
    return INTERNAL_PROJECT if cur and own and cur[1] == own[1] else None


def is_internal_idea(task) -> bool:
    return idea_project(task) == INTERNAL_PROJECT


def owns_idea(cfg, task, spec_id=None, claims=None) -> bool:
    """Does the idea belong to wt's store (matches its bare `SPEC-NNNN` ids)? True when the idea
    is internal or has no project (a lookup, not a choice of project: SPEC-0849), or when wt's spec at `spec_id` (default: the idea's own `:SPEC:`) already names
    it as `source_idea`: an explicit claim, e.g. an idea promoted `--internal` from another
    project's `:PROJECT:`. The claim must also pass the SPEC-0267 identity rule (the idea's
    `:CREATED:` on or before the spec's `created`): a reused `:ID:` that merely matches wt's
    `source_idea` string is not that spec's idea. Anything else is foreign (SPEC-0327 rule 1).
    `claims` is a precomputed
    `specs._spec_claims(cfg)`: callers walking many ideas pass it so wt's specs are parsed once."""
    if idea_namespace(task) == INTERNAL_PROJECT:
        return True
    from .workflow import _is_outbound_id, _load_spec_fm
    sid = (spec_id or task.properties.get("SPEC") or "").strip()
    idea_id = (task.properties.get("ID") or "").strip()
    if not idea_id:
        return False
    from .specs import _as_date, _idea_predates_spec, _spec_claims
    if not sid:           # not linked yet: any wt spec naming the idea is an explicit claim
        if claims is None:
            try:
                claims = _spec_claims(cfg)
            except (ValueError, OSError):
                return False
        return any(_idea_predates_spec(task, created)[0]
                   for _sid, _status, created in claims.get(idea_id, ()))
    if _is_outbound_id(sid):
        return False
    try:
        fm = _load_spec_fm(cfg, sid)
    except (ValueError, KeyError, OSError):
        return False
    fm = fm or {}
    return (link_value(fm, "source_idea") == idea_id
            and _idea_predates_spec(task, _as_date(fm.get("created")))[0])


def is_bare_spec_id(spec_id) -> bool:
    return str(spec_id or "").strip().upper().startswith("SPEC-")


def campaign_spec_path(cfg, state) -> Path:
    """The campaign's own spec file: the worktree copy when the worktree exists, else the repo
    root's. Raises ValueError when neither exists."""
    repo, spec = state.get("repo") or {}, state.get("spec") or {}
    rel = spec.get("rel_path")
    if not rel:
        raise ValueError(f"campaign {state.get('id')} has no spec rel_path")
    for base in (repo.get("worktree"), repo.get("root")):
        if base and (Path(base) / rel).is_file():
            return Path(base) / rel
    raise ValueError(f"campaign {state.get('id')}: spec file {rel} not found in its worktree "
                     f"or repo")


def _refusal(spec_id, project, why=None):
    why = why or (f"it would resolve against nightwright's own ({INTERNAL_PROJECT}) specs; use --path")
    return ValueError(f"{spec_id} is ambiguous in a {project} campaign: {why}")


def project_checkout_for_cwd(cfg, cwd):
    """`(project, toplevel)` when `cwd` is in a git checkout (main or linked worktree) of a
    registered non-internal project's `research.root`, else None. Matched on `--git-common-dir`
    (`specs._git_checkout`), not on the toplevel, so campaign worktrees count."""
    from . import specs as SP
    from .agentic import project as P
    from .rules import registered_projects

    cwd = Path(cwd)
    if not cwd.is_dir():
        return None
    cur = SP._git_checkout(cwd)
    if cur is None:
        return None
    try:
        reg_dir = SP._specs_dir(cfg)
        wt = SP._git_checkout(reg_dir) if Path(reg_dir).is_dir() else None
        if wt and wt[1] == cur[1]:              # wt's own repository: the store applies
            return None
        names = registered_projects(cfg)
    except (ValueError, KeyError, OSError):    # no specs dir / registry configured
        return None
    for name in names:
        if name == INTERNAL_PROJECT:
            continue
        try:
            root = P.project_root(cfg, name)
        except ValueError:
            continue
        reg = SP._git_checkout(root) if Path(root).is_dir() else None
        if reg and reg[1] == cur[1]:
            return name, cur[0]
    return None


def _scope(cfg, campaign, cwd):
    """`(cid, state, checkout)` naming the non-wt scope of a bare id: `state` is the live non-wt
    campaign `cid` (argument or `$NW_CAMPAIGN`), `checkout` is `project_checkout_for_cwd`'s answer.
    Each is None when it does not apply."""
    from .agentic import store

    cid = campaign if campaign is not None else os.environ.get("NW_CAMPAIGN", "")
    if cid:
        try:
            state = store.read_state(cfg, cid)
        except (ValueError, KeyError, OSError):    # unknown campaign / no data dir configured
            state = None
        project = (state or {}).get("project") or INTERNAL_PROJECT
        if state and project != INTERNAL_PROJECT and state.get("state") not in store.TERMINAL_STATES:
            return cid, state, None
    return cid, None, project_checkout_for_cwd(cfg, cwd if cwd is not None else Path.cwd())


def foreign_scope_path(cfg, spec_id, *, campaign=None, cwd=None):
    """`(path, origin)` when a bare `spec_id` is scoped to a non-wt project (a non-wt campaign in
    `$NW_CAMPAIGN`, or `cwd` in a checkout of a non-wt project), `None` when wt's own store
    applies. Raises ValueError when the scope cannot supply the id; never reads wt's store."""
    from . import specs as SP

    if not is_bare_spec_id(spec_id):
        return None
    spec_id = spec_id.strip()
    cid, state, found = _scope(cfg, campaign, cwd)
    if state:
        project = state["project"]
        if str(state.get("spec_id") or "").upper() == spec_id.upper():
            return campaign_spec_path(cfg, state), f"campaign {cid}"
        repo = state.get("repo") or {}
        for base in (repo.get("worktree"), repo.get("root")):
            if base and Path(base).is_dir():
                try:
                    return SP._find_spec(Path(base) / SPEC_DIR_REL, spec_id), f"campaign {cid}"
                except ValueError:
                    continue
        raise _refusal(spec_id, project)
    if found:
        project, top = found
        try:
            return SP._find_spec(top / SPEC_DIR_REL, spec_id), f"{project} checkout"
        except ValueError:
            raise _refusal(spec_id, project, f"no such spec in {top / SPEC_DIR_REL}; nightwright's own "
                           f"({INTERNAL_PROJECT}) specs are not consulted from a project checkout")
    return None


def resolve_in_scope(cfg, spec_id, *, campaign=None, cwd=None) -> Path:
    """Path of `spec_id` for a command that takes a bare id: scoped to the campaign / project
    checkout when there is one (`foreign_scope_path`), else today's `resolve_spec_path`."""
    from . import specs as SP

    if not spec_id:
        raise ValueError("spec id is required")
    hit = foreign_scope_path(cfg, spec_id, campaign=campaign, cwd=cwd)
    return hit[0] if hit else SP.resolve_spec_path(cfg, spec_id)


# ---- specs that are only on a campaign branch (SPEC-0732) ------------------------------------

def _owns_spec(state, spec_id) -> bool:
    ids = [state.get("spec_id"), (state.get("spec") or {}).get("id")]
    ids += [p.get("spec_id") for p in (state.get("split") or {}).get("parts") or []]
    return spec_id in (str(i or "").upper() for i in ids)


def find_on_campaigns(cfg, spec_id, *, campaign=None, cwd=None) -> dict | None:
    """`{"path", "text", "branch", "campaign"}` of a bare `spec_id` held by a live campaign
    worktree or a local `nw/*` branch of the scoped project, for a read after the normal lookup
    failed; None when there is none or the id is not bare. An owning campaign's copy wins over
    others. Raises ValueError when the winning copies have different file names. Never writes."""
    from . import spec_numbers as SN
    from . import specs as SP
    from .agentic import project as P
    from .agentic import store

    if not is_bare_spec_id(spec_id):
        return None
    spec_id = spec_id.strip().upper()
    num = spec_id.split("-", 1)[1]
    _cid, state, found = _scope(cfg, campaign, cwd)
    project = state["project"] if state else found[0] if found else INTERNAL_PROJECT

    def has_number(name):
        m = SP._NUM_RE.match(name)
        return bool(m) and m.group(1) == num and name.endswith(".md")

    try:
        specs_dir = (Path(SP._specs_dir(cfg)) if project == INTERNAL_PROJECT
                     else P.project_root(cfg, project) / SPEC_DIR_REL).resolve()
    except ValueError:
        return None
    probe = specs_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    checkout = SP._git_checkout(probe)
    top = checkout[0] if checkout else None
    rel_dir = specs_dir.relative_to(top).as_posix() if top else SPEC_DIR_REL
    try:
        campaigns = store.list_campaigns(cfg, project=project, include_terminal=True)
    except KeyError:                            # no data dir configured
        campaigns = []

    hits = []                                   # (rank, file name, result), newest first per rank
    for st in campaigns:
        repo = st.get("repo") or {}
        if st.get("state") in store.TERMINAL_STATES or not repo.get("worktree"):
            continue
        for path in sorted(Path(repo["worktree"], rel_dir).glob("*.md")):
            if not has_number(path.name):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                break
            hits.append((0 if _owns_spec(st, spec_id) else 2, path.name,
                         {"path": str(path.resolve()), "text": text,
                          "branch": repo.get("branch"), "campaign": st.get("id")}))
            break

    if top:
        out = SN._git(top, "for-each-ref", "--sort=-committerdate",
                      "--format=%(refname) %(objectname)", "refs/heads/nw/") or ""
        refs = [line.split(" ", 1) for line in out.splitlines()]
        trees: dict = {}
        SN._read_trees(top, rel_dir, [sha for _ref, sha in refs], trees)
        owner_of: dict = {}                     # branch -> its newest campaign
        for st in campaigns:
            owner_of.setdefault((st.get("repo") or {}).get("branch"), st)
        for ref, sha in refs:
            name = next((n for n in sorted(trees[sha]) if has_number(n)), None)
            if not name:
                continue
            branch = SN._short_ref(ref)
            st = owner_of.get(branch)
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            text = SN._git(top, "show", f"{sha}:{rel}")
            if text is None:
                continue
            hits.append((1 if st and _owns_spec(st, spec_id) else 3, name,
                         {"path": f"{branch}:{rel}", "text": text, "branch": branch,
                          "campaign": st.get("id") if st else None}))

    if not hits:
        return None
    best = min(rank for rank, _name, _hit in hits)
    winners = [(name, hit) for rank, name, hit in hits if rank == best]
    if len({name for name, _hit in winners}) > 1:
        listing = "; ".join(f"{name} on {hit['branch']} "
                            f"({'campaign ' + hit['campaign'] if hit['campaign'] else 'no campaign'})"
                            for name, hit in winners)
        raise ValueError(f"{spec_id} is used by different files: {listing}")
    return winners[0][1]
