"""The split-off parts a wait on an idea includes (SPEC-0744).

An idea is built when its own campaign is merged and the parts that its spec split off (the
`## Split remainders` lines, SPEC-0665) are built too. `holds` names the parts that still keep a
campaign waiting, `notices` the parts nobody filed, which never do."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

import yaml

from .. import specmeta as SM
from . import ordering as O
from . import queue as Q
from . import store

_CAMPAIGN_RE = re.compile(r"campaign (\S+) (is [A-Z_]+|abandoned)\b")


@dataclass
class Parts:
    open: list = field(default_factory=list)        # filed and not built: {kind, ref, spec, why, at}
    unfiled: list = field(default_factory=list)     # (spec id, title) of a line that names no work
    family: set = field(default_factory=set)        # every idea and spec the split leads to


def name(*ids) -> str:
    return " / ".join(i for i in ids if i)


_MAPS: dict = {}        # specs directory -> (its files' signatures, map)


def _spec_map(directory) -> dict:
    """`{id: (front matter, path)}` of the specs directory, read again only when a file changed."""
    with os.scandir(directory) as entries:
        found = sorted((e.name, e.stat()) for e in entries
                       if e.name[:1].isdigit() and e.name.endswith(".md"))
    sig = [(n, st.st_mtime_ns, st.st_size, st.st_ino) for n, st in found]
    kept = _MAPS.get(str(directory))
    if kept is None or kept[0] != sig:
        out, whole = {}, True
        for n, _st in found:
            fm = Q._reused_frontmatter(directory / n)
            whole = whole and fm is not None
            if fm and fm.get("id"):
                out[str(fm["id"])] = (fm, directory / n)
        kept = (sig, out)
        if whole:                           # a failed read may pass on the next call
            _MAPS[str(directory)] = kept
    return kept[1]


def _body(path) -> str:
    try:
        return SM.read_spec(path)[1] or ""
    except (OSError, ValueError, yaml.YAMLError):
        return ""


def _filed_as(cfg, spec_id, title) -> str | None:
    """The idea filed for a line that does not carry its id yet (SPEC-0702)."""
    marker = f"{spec_id} {SM._title_key(title)}"
    task = next((t for t in Q._ideas(cfg) if t.properties.get("REMAINDER") == marker), None)
    return Q._canon_id(task.properties.get("ID") or task.id) if task else None


def folded(lookup, ref: str, task) -> tuple:
    """`(ref, task)` of the idea `ref` was folded into, through at most five ideas; `lookup` gives
    the task of an idea id, or None."""
    for _ in range(5):
        into = Q._canon_id((task.properties.get("FOLDED_INTO") or "").strip())
        target = lookup(into) if into.startswith("IDEA-") else None
        if target is None:
            break
        ref, task = into, target
    return ref, task


def closed(task) -> bool:
    """Dropped, or closed without a spec: nobody will build it."""
    spec = (task.properties.get("SPEC") or "").strip()
    return task.state == "DROPPED" or not (spec or Q.idea_is_open(task))


def of_spec(cfg, at: dict, spec_id: str, seen=frozenset()) -> Parts:
    """The parts split off `spec_id`, whose file is found from the campaign-like state `at`."""
    memo = getattr(Q._READ_ONCE, "memo", None)
    directory = Q._specs_dir_of(at)
    key = ("split parts", str(directory), spec_id)
    if memo is not None and key in memo:
        return memo[key]
    out = _of_spec(cfg, at, directory, spec_id, seen | {(str(directory), spec_id)})
    if memo is not None and not seen:       # a nested read leaves out what its caller has seen
        memo[key] = out
    return out


def _of_spec(cfg, at, directory, spec_id, seen) -> Parts:
    out = Parts()
    try:
        path = Q._find_dep_spec(directory, spec_id)
    except (OSError, ValueError):
        return out
    fm, body = Q._reused_frontmatter(path), _body(path)
    if not fm:
        return out
    if SM.parse_remainders(body) == ([], []) and fm.get("kind") != "epic" \
            and fm.get("status") != "superseded":
        return out                          # nearly every spec: no other file is read
    specs = {**_spec_map(directory), spec_id: (fm, path)}
    bodies = {spec_id: body}

    def body_of(sid):
        if sid not in bodies:
            bodies[sid] = _body(specs[sid][1])
        return bodies[sid]

    lines = SM.open_remainders(spec_id, specs, body_of)
    out.family = {*bodies, *(e["ref"] for b in bodies.values()
                             for e in SM.parse_remainders(b)[0] if e["ref"])}
    for owner, line in lines:
        entries, _ = SM.parse_remainders(f"## Split remainders\n\n{line}\n")
        if not entries:
            out.unfiled.append((owner, line.removeprefix("- ")))
            continue
        _add_line(cfg, at, directory, owner, entries[0], out, seen)
    return out


def _add_line(cfg, at, directory, owner: str, line: dict, out: Parts, seen) -> None:
    """One parsed line of `owner`'s `## Split remainders`, added to `out`."""
    kind, ref, title = line["kind"], line["ref"], line["title"]
    if kind == "unfiled":
        kind, ref = "idea", _filed_as(cfg, owner, title)
    if ref is None:
        out.unfiled.append((owner, title))
        return
    out.family.add(ref)
    if kind == "spec":
        met, why, _live = Q._spec_after_met(cfg, at, ref)
        part_at, part_spec = at, None
    else:
        task = Q._idea_task(cfg, ref)
        if task is None:
            out.unfiled.append((owner, name(ref, title)))
            return
        # a duplicate: the work is the idea it was folded into
        ref, task = folded(lambda i: Q._idea_task(cfg, i), ref, task)
        out.family.add(ref)
        met, why, part_at, part_spec = Q._idea_itself_met(cfg, at, ref)
        met = met or closed(task)
    if not met and why.endswith(f"{ref} not found"):
        out.unfiled.append((owner, name(ref, title)))
    elif not met:
        if all(p["ref"] != ref for p in out.open):
            out.open.append({"kind": kind, "ref": ref, "spec": part_spec, "why": why,
                             "at": part_at})
    elif part_spec and (str(Q._specs_dir_of(part_at)), part_spec) not in seen:
        # built, but its spec is not next to this one: its own parts were not followed
        sub = of_spec(cfg, part_at, part_spec, seen)
        out.open += [p for p in sub.open if all(p["ref"] != o["ref"] for o in out.open)]
        out.unfiled += sub.unfiled
        out.family |= sub.family


def of_lines(cfg, at: dict, spec_id: str, body: str, filed: dict) -> Parts:
    """SPEC-0759: the filed lines of an unmerged campaign's `## Split remainders`, as `of_spec`
    gives the parts of a merged spec. `filed` is `{title key: idea id}` of its split record."""
    out, directory = Parts(family={spec_id} if spec_id else set()), Q._specs_dir_of(at)
    for line in SM.parse_remainders(body)[0]:
        if line["ref"]:
            out.family.add(line["ref"])
        if line["kind"] not in ("unfiled", "idea", "spec"):
            continue
        if line["kind"] == "unfiled" and (ref := filed.get(SM._title_key(line["title"]))):
            line = {**line, "kind": "idea", "ref": ref}
        _add_line(cfg, at, directory, spec_id, line, out, set())
    return out


# ---- who waits for whom ---------------------------------------------------------------------

def _ids(state: dict) -> set:
    return {Q._canon_id(i) for i in (Q._idea_id_of(state), state.get("spec_id"),
                                     (state.get("spec") or {}).get("id"), state.get("id")) if i}


def _node(cfg, at: dict, kind: str, ref: str) -> tuple[set, dict, list]:
    """`(ids, state, wait entries)` of the work `ref` names: its live campaign, else the idea."""
    if kind == "campaign":
        try:
            camp = store.read_state(cfg, ref)
        except (OSError, ValueError, KeyError):
            return {ref}, at, []
    elif kind == "idea":
        camp = next((c for c in Q._campaigns(cfg, idea_id=ref) if c.get("kind") == "idea"
                     and Q._canon_id(Q._idea_id_of(c) or "") == ref), None)
    else:
        camp = next(iter(Q._campaigns(cfg, project=at.get("project"), spec_id=ref)), None)
    ids = {ref}
    if camp is not None and camp.get("state") not in Q.TERMINAL_STATES:
        ids |= _ids(camp)
        at, waits = Q._in_project(cfg, at, camp.get("project"), camp), Q.live_after(cfg, camp)
        spec = camp.get("spec_id")
    else:
        task = Q._idea_task(cfg, ref) if kind == "idea" else None
        spec = ref if kind == "spec" else None
        waits = []
        if task is not None:
            at = Q._in_project(cfg, at, task.properties.get("PROJECT"))
            waits = Q.after_entries({"after": [Q._canon_id(r) for r in Q._idea_after_refs(task)]})
            spec = (task.properties.get("SPEC") or "").strip() or None
    if spec:
        ids.add(spec)
        try:
            fm = Q._reused_frontmatter(Q._find_dep_spec(Q._specs_dir_of(at), spec))
        except (OSError, ValueError):
            fm = None
        waits = waits + [{"ref": d, "kind": "spec"} for d in Q._readiness_dep_ids(fm or {}) or []]
    return ids, at, waits


def _waits_for(cfg, part: dict, goals: set) -> bool:
    """Whether `part` waits, directly or through other work, for one of `goals`. Finished work
    leads nowhere, and an idea leads to its open parts as well."""
    todo, seen = [(part["at"], part["kind"], part["ref"])], set()
    while todo:
        at, kind, ref = todo.pop()
        if (kind, ref) in seen:
            continue
        seen.add((kind, ref))
        ids, at, waits = _node(cfg, at, kind, ref)
        if ids & goals:
            return True
        for entry in waits:
            to, ref = entry["kind"], entry["ref"]
            if to != "idea":
                met = (Q.after_met(cfg, at, entry)[0] if to == "campaign"
                       else Q._spec_after_met(cfg, at, ref)[0])
                if not met:
                    todo.append((at, to, ref))
                continue
            met, _why, its, spec = Q._idea_itself_met(cfg, at, ref)
            if not met:
                todo.append((at, to, ref))
            elif spec and not O.files_wait(entry):
                parts = of_spec(cfg, its, spec)
                if not ids & parts.family:
                    todo += [(p["at"], p["kind"], p["ref"]) for p in parts.open]
    return False


def held(cfg, waiter: dict, parts: Parts) -> list[dict]:
    """The open parts that keep `waiter` waiting. None for a waiter that is a part of the split
    itself, and no part that waits for the waiter: either would never end."""
    own = _ids(waiter)
    if own & parts.family:
        return []
    return [p for p in parts.open if not (own and _waits_for(cfg, p, own))]


def held_after_built(cfg, waiter: dict, idea_id: str) -> list[dict]:
    """SPEC-0776: the open parts that keep `waiter` waiting on the idea `idea_id` once that idea is
    built and has a spec, else []. The ones `holds` names."""
    met, _why, at, spec = Q._idea_itself_met(cfg, waiter, idea_id)
    return held(cfg, waiter, of_spec(cfg, at, spec)) if met and spec else []


def waited(cfg, waiter: dict, entry: dict, lines_of) -> list[str]:
    """SPEC-0759: the refs of the work `waiter`'s `after` entry still waits for, [] when it is
    met: the ref itself while that work is not built, and for an idea wait also the filed,
    unbuilt parts split off it, and theirs in turn, as `held` keeps them. `lines_of(at, kind,
    ref)` is `(spec id, body, {title key: idea id})` of the unmerged campaign that builds that
    work, else None."""
    if not Q.after_whys(cfg, waiter, entry):
        return []
    top, kind = entry["ref"], entry.get("kind") or "spec"
    if kind != "idea" or O.files_wait(entry):           # SPEC-0897
        return [top]
    whole, built, seen = Parts(), False, {top}
    todo = [(waiter, "idea", top)]
    while todo:
        at, kind, ref = todo.pop(0)
        if kind == "idea":
            met, _why, at, spec = Q._idea_itself_met(cfg, at, ref)
        else:
            met, spec = Q._spec_after_met(cfg, at, ref)[0], ref
        if ref == top:
            built = met
        found = None if met else lines_of(at, kind, ref)
        if found:
            parts = of_lines(cfg, at, *found)
        else:
            parts = of_spec(cfg, at, spec) if spec else Parts()
        whole.family |= parts.family
        for part in parts.open:
            if part["ref"] not in seen:
                seen.add(part["ref"])
                whole.open.append(part)
                todo.append((part["at"], part["kind"], part["ref"]))
    return ([] if built else [top]) + [p["ref"] for p in held(cfg, waiter, whole)]


def holds(cfg, waiter: dict, idea_id: str, at: dict, spec_id: str) -> list[str]:
    """Why `waiter`, which waits on the built idea `idea_id` with spec `spec_id`, still waits: one
    text per part `held` keeps."""
    out, built = [], name(idea_id, spec_id)
    for part in held(cfg, waiter, of_spec(cfg, at, spec_id)):
        ref, camp = part["ref"], _CAMPAIGN_RE.search(part["why"])
        if camp and camp[2] == "abandoned":     # no ordinary wait: the conductor must see it
            out.append(f"after {built}: its split-off part {name(ref, part['spec'])}: "
                       f"campaign {camp[1]} abandoned")
            continue
        # `quiet.waited_ids` reads the ids after the last "waiting on"
        out.append(f"waiting on {ref} (after: {built} is built; waiting on its split-off part "
                   f"{name(ref, part['spec'])}, "
                   + (f"campaign {camp[1]} {camp[2]})" if camp else "which has no campaign)"))
    return out


def notices(cfg, state: dict) -> list[str]:
    """One line per built idea that `state` waits on and whose spec has parts nobody filed."""
    out = []
    for entry in Q.live_after(cfg, state):
        if entry["kind"] != "idea" or O.files_wait(entry):
            continue
        met, _why, at, spec = Q._idea_itself_met(cfg, state, entry["ref"])
        missing = of_spec(cfg, at, spec).unfiled if met and spec else []
        if missing:
            out.append(f"not waiting for {len(missing)} split-off part(s) of "
                       f"{name(entry['ref'], spec)} that no open idea or spec tracks: "
                       + "; ".join(title[:80] for _owner, title in missing))
    return out
