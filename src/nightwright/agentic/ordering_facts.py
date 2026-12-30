"""SPEC-0741: the facts `ordering` reads, from the campaigns, their branches and specs, and the
ideas, and the schedule it estimates with (SPEC-0749). Reads only."""
from __future__ import annotations

import math
import re
from functools import lru_cache
from pathlib import Path

import yaml

from .. import explore as EX
from .. import specmeta as SM
from ..spec_scope import idea_namespace
from . import forecast as FC
from . import gitops as git
from . import gitrefs
from . import order_hand as OH
from . import ordering as O
from . import ordering_history as H
from . import ordering_scout as SC
from . import project as P
from . import provenance as PV
from . import queue as Q
from . import remainders as RM
from . import split_parts as SPL
from . import store

MODES = ("suggest", "auto", "off")
_GONE = ("MERGED", "ABANDONED")
_PATH_RE = re.compile(r"[A-Za-z0-9_.@+\-/]+")


# ---- the setting ------------------------------------------------------------------------------

def mode_for(cfg, project) -> tuple[str, list[str]]:
    """`(mode, problems)` for `project`: `agentic.project_ordering.<project>.mode` over
    `agentic.ordering.mode`. Only the user config is read, never `.nw/project.yaml`."""
    agentic = (cfg or {}).get("agentic") or {}
    per = agentic.get("project_ordering")
    layers = [("agentic.ordering", agentic.get("ordering"))]
    if isinstance(per, dict):
        layers.append((f"agentic.project_ordering.{project}", per.get(project)))
    elif per is not None:
        layers.append(("agentic.project_ordering", per))
    value, problem = "suggest", None
    for name, layer in layers:
        if layer is None:
            continue
        if not isinstance(layer, dict):
            value, problem = "off", f"{name}: {layer!r} is not a mapping; reading as off"
        elif "mode" in layer:
            mode = "off" if layer["mode"] is False else layer["mode"]    # a bare YAML `off`
            if isinstance(mode, str) and mode in MODES:
                value, problem = mode, None
            else:
                value = "off"
                problem = f"{name}.mode: {mode!r} is not {' or '.join(MODES)}; reading as off"
    return value, [problem] if problem else []


def keeps_wait(cfg, project, entry: dict) -> bool:
    """SPEC-0837: whether ordering judges this wait itself, so that the lateness check counts it
    as needed: its own wait, while it is on for the project."""
    return O.own_wait(entry) and O.suggesting(mode_for(cfg, project)[0])


# ---- one campaign -----------------------------------------------------------------------------

def _project_of(state: dict) -> str:
    return state.get("project") or Q.INTERNAL_PROJECT


def _spec_ideas(cfg) -> dict:
    """`{(project, spec id): [idea id]}` from every idea's `:SPEC:`: how `after_met` finds the
    campaign an idea id waits for when the idea has no campaign of its own."""
    out: dict = {}
    for task in Q._ideas(cfg):
        spec = (task.properties.get("SPEC") or "").strip().upper()
        if spec:
            project = idea_namespace(task)
            out.setdefault((project, spec), []).append(
                str(task.properties.get("ID") or task.id).strip())
    return out


def _aliases(spec_ideas: dict, state: dict) -> list[str]:
    """The idea ids, other than its own, that mean this campaign."""
    own = str(Q._idea_id_of(state) or "").upper()
    ideas = spec_ideas.get((_project_of(state), RM._spec_id(state).upper()), ())
    return [i for i in ideas if i.upper() != own]


def _spec_text(state: dict) -> str | None:
    """A merged campaign's spec in the base checkout; else the one in its worktree or on its
    branch, the base checkout's when it has no branch."""
    if state.get("state") != "MERGED":
        text, from_branch = Q._campaign_spec_text(state)
        if from_branch:
            return None if text is None else text.replace("\r\n", "\n")
    root = (state.get("repo") or {}).get("root")
    rel = ((state.get("spec") or {}).get("rel_path")
           or (state.get("split") or {}).get("original_rel"))
    if not root or not rel:
        return None
    try:
        return (Path(root) / rel).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _parse_spec(text: str) -> tuple[dict, str]:
    try:
        front, body = SM.split_frontmatter(text)
    except (ValueError, yaml.YAMLError, RecursionError):
        return {}, text
    return (front if isinstance(front, dict) else {}), body


def _remainders(cfg, state: dict, body: str, newest_of_idea) -> list[dict]:
    """The unfiled and idea lines of the spec's `## Split remainders`."""
    lines = [e for e in SM.parse_remainders(body)[0] if e["kind"] in ("unfiled", "idea")]
    if not lines:
        return []
    try:
        filed = RM.load(cfg, state["id"])["parts"]
    except (OSError, ValueError):
        filed = {}
    out = []
    for line in lines:
        ref = line["ref"] or (filed.get(SM._title_key(line["title"])) or {}).get("idea_id")
        part = {"title": line["title"], "ref": ref, "spec_id": None, "campaign": None,
                "built": False}
        if ref:
            camp = newest_of_idea(ref)
            task = Q._idea_task(cfg, ref)
            part["campaign"] = (camp or {}).get("id")
            filed_spec = (task.properties.get("SPEC") or "").strip() if task else ""
            part["spec_id"] = (camp or {}).get("spec_id") or filed_spec or None
            part["built"] = Q.after_met(cfg, state, {"ref": ref, "kind": "idea"})[0]
        out.append(part)
    return out


def _entry(cfg, state: dict, aliases: list, newest_of_idea) -> dict:
    text = _spec_text(state)
    front, body = _parse_spec(text) if text is not None else ({}, "")
    idea = Q._idea_id_of(state)
    parked_in = {"WAITING": "waiting", "PARKED": "park"}.get(state.get("state"))
    entry = {
        "resume_to": (state.get(parked_in) or {}).get("resume_to") if parked_in else None,
        "id": state["id"], "state": state.get("state"), "kind": state.get("kind") or "spec",
        "project": _project_of(state), "priority": Q._priority(state),
        "created_at": state.get("created_at") or "",
        "created_at": state.get("created_at"), "order": Q.admission_key(state),
        "spec_id": RM._spec_id(state) or None,
        "idea": {"id": idea} if idea else {}, "aliases": aliases,
        "after": Q.live_after(cfg, state), "after_removed": list(state.get("after_removed") or []),
        "depends_on": Q._readiness_dep_ids(front) or [], "diff": [], "added": [], "named": [],
        "text": body, "body": body, "title": str(front.get("title") or ""), "summary": "",
        "remainders": _remainders(cfg, state, body, newest_of_idea)}
    task = Q._idea_task(cfg, idea) if idea else None
    if task is not None:                        # what the order scout reads (SPEC-0757)
        entry["title"] = task.heading
        entry["summary"] = EX.idea_summary_text(cfg, task)
        if text is None:
            entry["text"] = f"{entry['title']}\n{entry['summary']}"
    return entry


# ---- waits and estimates (SPEC-0759) ----------------------------------------------------------

def _add_waits(cfg, entries: dict, states: dict, ids: dict, progress) -> None:
    """`waits` of the live campaigns: for each `after` entry, the refs it still waits for;
    `dep_waits`, the `depends_on` ids readiness holds unmet; and `spec_parts`, the `spec` lines
    of the split remainders (`remainders` has the other ones)."""
    read: dict = {}

    def lines_of(at, _kind, ref):
        cid = O.resolve(ids, ref, at.get("project") or Q.INTERNAL_PROJECT)
        if cid is None or states[cid].get("state") == "MERGED":
            return None
        if cid not in read:
            text = _spec_text(states[cid])
            try:
                filed = RM.load(cfg, cid)["parts"]
            except (OSError, ValueError):
                filed = {}
            read[cid] = None if text is None else (
                RM._spec_id(states[cid]), _parse_spec(text)[1],
                {k: v.get("idea_id") for k, v in filed.items()})
        return read[cid]

    for cid, entry in entries.items():
        progress()
        if entry["state"] not in _GONE:
            st = states[cid]
            entry["waits"] = {e["ref"]: SPL.waited(cfg, st, e, lines_of) for e in entry["after"]}
            entry["dep_waits"] = [d for d in entry["depends_on"]
                                  if Q._dep_blocker(cfg, st, str(d), entry["spec_id"])]
            entry["spec_parts"] = [
                {"ref": line["ref"], "built": Q._spec_after_met(cfg, st, line["ref"])[0]}
                for line in SM.parse_remainders(entry["body"])[0] if line["kind"] == "spec"]


def _add_scout(cfg, entries: dict, problems: list) -> dict:
    """Fill `scout_files` of the live campaigns from the order scout's cache and return `needs`,
    `{waiting: {waited on: verdict}}`; both of the current texts only. Reads only."""
    try:
        cache = SC.load(cfg)
    except SC.CacheError as e:
        problems.append(str(e))
        cache = {"files": {}, "needs": {}}
    keys = {cid: SC.text_key(e) for cid, e in entries.items() if e["state"] not in _GONE}
    needs: dict = {}
    for cid, key in keys.items():
        entries[cid]["scout_files"] = cache["files"].get(key)
        for other, theirs in keys.items():
            verdict = cache["needs"].get(SC.pair_key(key, theirs))
            if other != cid and verdict:
                needs.setdefault(cid, {})[other] = verdict
    return needs


# ---- files ------------------------------------------------------------------------------------

def _merge_settings(cfg, project) -> tuple[str | None, list[str]]:
    """`(base, regenerated paths)` of the project's merge settings."""
    try:
        doc = P.project_config(cfg, project)
    except (ValueError, OSError, KeyError):
        return None, []
    merge = doc.get("merge") or {}
    return (merge.get("base") or doc.get("base"),
            [str(r["path"]) for r in merge.get("regenerate") or ()
             if isinstance(r, dict) and r.get("path")])


class _Unlisted(Exception):
    """`ls-tree` failed; raising keeps the failure out of the cache."""


def _ls_tree(repo, rev) -> frozenset:
    r = git.git(repo, "ls-tree", "-r", "-z", "--name-only", rev, check=False)
    if r.returncode != 0:
        raise _Unlisted
    return frozenset(p for p in r.stdout.split("\0") if p)


# SPEC-0987: a commit id fixes the answer, so these two are kept for the life of the process
@lru_cache(maxsize=64)
def _listed(repo: str, commit: str) -> frozenset:
    return _ls_tree(repo, commit)


@lru_cache(maxsize=256)
def _changed(repo: str, base: str, head: str) -> tuple:
    return tuple(git.changed_files(repo, base, head=head, renames=False))


def _base_files(repo, base) -> set[str]:
    commit = gitrefs.known(repo, base)
    try:
        return set(_listed(str(repo), commit) if commit else _ls_tree(repo, base))
    except _Unlisted:
        return set()


def _diff(repo, base, branch) -> list[str]:
    try:
        if not branch or not git.branch_exists(repo, branch):
            return []
        ref = f"refs/heads/{branch}"
        old, new = gitrefs.known(repo, base), gitrefs.known(repo, ref)
        if not old or not new:
            return git.changed_files(repo, base, head=ref, renames=False)
        return [] if old == new else list(_changed(str(repo), old, new))
    except (git.GitError, OSError):
        return []


def _written_paths(body: str) -> set[str]:
    return {t.removeprefix("./").rstrip(".") for t in _PATH_RE.findall(body)}


def _add_files(cfg, entries: dict, states: dict, merge: dict, progress) -> dict:
    """Fill `diff`, `added` and `named` of the live campaigns; `{project: the files of its
    base}`."""
    base_files: dict = {}
    existing: dict = {}                       # id -> the files of its base
    for cid, entry in entries.items():
        progress()
        if entry["state"] in _GONE:
            continue
        repo = states[cid].get("repo") or {}
        root = repo.get("root")
        if not root or not Path(root).is_dir():
            continue
        base = merge[entry["project"]][0] or repo.get("base") or "main"
        if (root, base) not in base_files:
            base_files[(root, base)] = _base_files(root, base)
        existing[cid] = base_files[(root, base)]
        entry["diff"] = _diff(root, base, repo.get("branch"))
        entry["added"] = [p for p in entry["diff"] if p not in existing[cid]]
    for cid, files in existing.items():
        entry = entries[cid]
        others = {p for other, e in entries.items()
                  if other != cid and e["project"] == entry["project"] for p in e["added"]}
        entry["named"] = sorted(p for p in _written_paths(entry["body"])
                                if p in files or p in others)
    repo_files: dict = {}
    for cid, files in existing.items():
        if files:            # none: the base cannot be listed, and the scout does not ask
            repo_files.setdefault(entries[cid]["project"], set()).update(files)
    return repo_files


# ---- the schedule (SPEC-0749) -----------------------------------------------------------------

def _add_schedule_facts(entry: dict, state: dict, job: dict | None) -> None:
    """`job` is the campaign's forecast job; a `HANDED_OFF` one has none."""
    waiting = state.get("state") == "WAITING"
    took = job and job["took"]
    entry["duration"] = sum(took) / 2 if took else None
    entry["slot_item"] = bool(
        job and job["take"] in ("waiting", "queued") and not job["after"]
        and not (waiting and (state.get("waiting") or {}).get("resume_to") == "GATING"))
    entry["slot"] = list(Q.slot_key(state, not waiting)[1:])
    entry["priority_locked"] = PV.priority_locked(state)
    place = OH.place_of(state) if state.get("state") in ("QUEUED", *OH.HELD_STATES) else None
    entry["place_locked"] = bool(place and place.get("moved"))              # SPEC-0802
    entry["for_human"] = PV.for_human(state)


def _schedule(jobs: list, slots: int):
    """`schedule(priorities, waits, removed)` of `ordering.compute` over the forecast jobs, with
    the midpoint of each range. The runner lease is not read."""
    def middle(pair):
        return None if pair is None else (sum(pair) / 2,) * 2

    def schedule(priorities: dict, waits: dict, removed: dict | None = None):
        if any(job["take"] and job["took"] is None for job in jobs):
            return None
        run = []
        for job in jobs:
            st = job["st"]
            if st["id"] in priorities:
                st = {**st, "priority": priorities[st["id"]]}
                if not (st.get("place") or {}).get("moved"):       # SPEC-0802
                    st.pop("place", None)
            after = job["after"] - set((removed or {}).get(st["id"], ()))
            run.append({**job, "st": st, "after": after | set(waits.get(st["id"], ())),
                        "took": middle(job["took"]), "floor": middle(job["floor"])})
        ends = FC.simulate(run, slots, 0)
        return {cid: end for cid, end in ends.items() if not math.isinf(end)}

    return schedule


# ---- past conflicts (SPEC-0886) ---------------------------------------------------------------

def _add_history(cfg, facts: dict, states: dict, merge: dict, progress) -> None:
    """`history`, `released` and `lapsed`. A history that cannot be read is left empty."""
    from . import ordering_store as ST          # imports this module
    facts["released"], facts["lapsed"] = ST.lapsed_facts(cfg)
    facts["history"] = {}
    bases = {p: merge[p][0] if p in merge else _merge_settings(cfg, p)[0]
             for p, mode in facts["modes"].items() if O.suggesting(mode)}
    try:
        rows = H.update(cfg, {cid: {**s, "_project": _project_of(s)} for cid, s in states.items()},
                        bases, progress=progress, problems=facts["problems"])
        facts["history"] = {p: H.summarize(rows, p, facts["generated"].get(p) or ())
                            for p in bases}
    except Exception as e:                      # noqa: BLE001 — ordering works without it
        facts["problems"].append(f"past conflicts unread: {type(e).__name__}: {e}")


# ---- all of them ------------------------------------------------------------------------------

def collect(cfg) -> dict:
    """The facts of every campaign that is not merged or abandoned, and of their merged
    prerequisites, with each project's mode and the settings problems."""
    return gather(cfg)[0]


def ref_states(cfg) -> dict:
    """`{id: state}` of every campaign a ref can mean: all but the abandoned ones."""
    return {s["id"]: s for s in store.list_campaigns(cfg, include_terminal=True)
            if s.get("state") != "ABANDONED"}


def ref_entries(cfg, states: dict) -> dict:
    """What `ordering.resolve` reads, for `ref_states`' campaigns."""
    spec_ideas = _spec_ideas(cfg)
    return {cid: {"id": cid, "state": s.get("state"), "project": _project_of(s),
                  "order": Q.admission_key(s), "created_at": s.get("created_at") or "",
                  "idea": {"id": Q._idea_id_of(s)},
                  "aliases": _aliases(spec_ideas, s), "spec_id": RM._spec_id(s) or None}
            for cid, s in states.items()}


@Q.read_once()                                 # one org load for the whole computation
def gather(cfg, *, progress=None) -> tuple:
    """`(facts, schedule)`; the schedule is None when every project's mode is off. `progress` is
    called once per campaign in the loops that take long, so the runner's tick can say it is
    alive (SPEC-0313)."""
    progress = progress or (lambda: None)
    states = ref_states(cfg)
    live = [s for s in states.values() if s.get("state") != "MERGED"]
    modes, problems = {}, []
    for project in sorted({_project_of(s) for s in live}):
        modes[project], found = mode_for(cfg, project)
        problems += [p for p in found if p not in problems]
    if not any(map(O.suggesting, modes.values())):
        return {"campaigns": {}, "modes": modes, "generated": {}, "repo_files": {},
                "problems": problems, "history": {}}, None

    ids = ref_entries(cfg, states)

    def newest_of_idea(ref):
        own = [e for e in ids.values()
               if str(e["idea"]["id"] or "").upper() == ref.upper()]
        hits = own or [e for e in ids.values() if ref.upper() in O.names(e)]
        return max(hits, key=lambda e: (e["created_at"], e["id"]), default=None)

    def entry_of(state):
        progress()
        return _entry(cfg, state, ids[state["id"]]["aliases"], newest_of_idea)

    entries = {s["id"]: entry_of(s) for s in live}
    for entry in list(entries.values()):
        for ref in O.refs(entry):
            found = O.resolve(ids, ref, entry["project"], entry["id"])
            if found and found not in entries:
                entries[found] = entry_of(states[found])

    listed = list(states.values())
    for entry in entries.values():                      # SPEC-0818: no suggestion waits on these
        if entry["state"] == "MERGED":
            continue
        progress()
        found = [ref for ref, kind in ((entry["idea"].get("id"), "idea"),
                                       (entry["spec_id"], "spec"), (entry["id"], "campaign"))
                 if ref and Q.follow_up_of(cfg, {"ref": ref, "kind": kind},
                                           project=entry["project"], campaigns=listed)]
        if found:
            entry["follow_ups"] = found
    _add_waits(cfg, entries, states, ids, progress)
    # the sample cache is in the data dir, which a listing does not write
    jobs = FC.jobs(cfg, keep_samples=False, progress=progress)
    by_id = {job["st"]["id"]: job for job in jobs}
    for state in live:
        progress()
        _add_schedule_facts(entries[state["id"]], state, by_id.get(state["id"]))
    slots = Q.slots_for(cfg)
    busy = sum(job["take"] == "running" and Q.needs_claude(job["st"]) for job in jobs)

    merge = {p: _merge_settings(cfg, p) for p in {e["project"] for e in entries.values()}}
    repo_files = _add_files(cfg, entries, states, merge, progress)
    needs = _add_scout(cfg, entries, problems)
    facts = {"campaigns": entries, "modes": modes, "repo_files": repo_files, "needs": needs,
             "generated": {p: generated for p, (_base, generated) in merge.items()},
             "problems": problems, "free_slots": max(0, slots - busy)}
    _add_history(cfg, facts, states, merge, progress)
    return facts, _schedule(jobs, slots)
