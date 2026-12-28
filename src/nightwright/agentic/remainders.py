"""Split-off parts of a merged spec are filed as ideas and queued (SPEC-0702).

The `## Split remainders` lines of a campaign's spec (SPEC-0665) become ideas; the parts that
need nothing from the spec are queued when implementation starts, the rest when the campaign is
`MERGED`. The record lives in `<campaign dir>/remainders.json`, never in `state.json`, which a
step in flight overwrites with its own copy."""
from __future__ import annotations

import json
from pathlib import Path

from .. import explore as EX
from .. import identity as ID
from .. import org as ORG
from .. import org_write as OW
from .. import specmeta as SM
from .. import specs as SP
from ..spec_links import NONE, link_value, raw_value
from . import close as CL
from . import escalations as ESC
from . import followups as FU
from . import git_net
from . import gitops as git
from . import project as P
from . import queue as Q
from . import store

RECORD = "remainders.json"
_NO_SPEC_KINDS = ("split", "merge", "fixforward", "revert")


def _spec_id(state: dict) -> str:
    return state.get("spec_id") or (state.get("spec") or {}).get("id") or ""


def eligible(state: dict) -> bool:
    """A campaign with an internal governing spec of its own."""
    sid = _spec_id(state)
    return bool(sid and state.get("kind") not in _NO_SPEC_KINDS
                and (state.get("spec") or {}).get("rel_path")
                and not SP._is_outbound_spec_id(sid))


def _project(state: dict) -> str:
    return state.get("project") or Q.INTERNAL_PROJECT


# ---- the record -----------------------------------------------------------------------------

def _path(cfg, cid) -> Path:
    return store.campaign_dir(cfg, cid) / RECORD


def load(cfg, cid) -> dict:
    try:
        rec = json.loads(_path(cfg, cid).read_text(encoding="utf-8"))
    except FileNotFoundError:
        rec = {}
    rec.setdefault("parts", {})
    return rec


def _save(cfg, cid, rec: dict) -> None:
    store._atomic_write(_path(cfg, cid), json.dumps(rec, indent=2, ensure_ascii=False) + "\n")


def _slot(rec: dict, key: str, title: str) -> dict:
    return rec["parts"].setdefault(key, {
        "title": title, "idea_id": None, "campaign": None, "stamped": None, "skipped": False,
        "error": None})


def stamped_lines(cfg, state: dict) -> list[tuple[str, str]]:
    """`(idea id, title)` of every line the close step wrote an id on, for `spec_drift`."""
    try:
        parts = load(cfg, state["id"])["parts"].values()
    except (OSError, ValueError, KeyError):
        return []
    return [(p["stamped"], p["title"]) for p in parts if p.get("stamped")]


def show_lines(cfg, state: dict) -> list[str]:
    """What `nw campaign show` prints: each part of the record."""
    try:
        parts = load(cfg, state["id"])["parts"].values()
    except (OSError, ValueError):
        return [f"split remainders: {RECORD} unreadable"]
    out = []
    for p in parts:
        status = (f"campaign {p['campaign']}" if p.get("campaign") else "not queued")
        if p.get("skipped"):
            status += " (skipped)"
        if p.get("error"):
            status += f": {p['error']}"
        out.append(f"remainder {p.get('idea_id') or '(not filed)'} {p['title']}: {status}")
    return out


# ---- the lines ------------------------------------------------------------------------------

def _front(text: str) -> dict:
    try:
        fm, _ = SM.split_frontmatter(text)
    except Exception:                       # noqa: BLE001 — a broken front matter has no links
        return {}
    return fm if isinstance(fm, dict) else {}


def _spec_ids(state: dict, front: dict) -> list[str]:
    """The spec and the specs it supersedes, whose `:REMAINDER:` ideas are reused."""
    return [_spec_id(state), *SM._id_list(front.get("supersedes"))]


def _markers(state: dict, front: dict, key: str) -> set:
    return {f"{sid} {key}" for sid in _spec_ids(state, front)}


def _fresh_ideas(cfg) -> list:
    ORG.invalidate_tasks_cache()
    return [t for t in ORG.load_tasks(cfg) if t.is_idea]


def _id_of(task) -> str:
    return task.properties.get("ID") or task.id


def analyze(state: dict, entries: list) -> dict:
    """`{title key: part}` of the unfiled and idea lines, siblings before the parts that need
    them. `held` says why a note keeps the part from being queued; `independent` is true when
    neither it nor any sibling it needs needs this spec."""
    siblings = SM.remainder_siblings(entries)
    sid = _spec_id(state)
    parts = {}
    for key, entry in siblings.items():
        notes = SM.remainder_notes(entry, entries)
        needed = SM.sibling_needs(notes["needs"], siblings)
        refs = {siblings[k].get("ref") for k in needed} | {siblings[k]["title"] for k in needed}
        parts[key] = {
            "key": key, "entry": entry, "title": entry["title"], "scope": entry["scope"],
            "project": notes["project"] or _project(state), "held": notes["problem"],
            "siblings": needed, "this": "this" in notes["needs"] or sid in notes["needs"],
            "external": [n for n in notes["needs"]
                         if n not in refs and n not in ("this", sid)]}
    changed = True
    while changed:                          # a problem holds every dependent too
        changed = False
        for part in parts.values():
            bad = next((k for k in part["siblings"] if parts[k]["held"]), None)
            if bad and not part["held"]:
                part["held"] = f"needs {parts[bad]['title']}, which is not queued"
                changed = True
    for part in parts.values():
        part["independent"] = not (part["held"] or part["this"])
    changed = True
    while changed:
        changed = False
        for part in parts.values():
            if part["independent"] and not all(parts[k]["independent"] for k in part["siblings"]):
                part["independent"] = False
                changed = True
    ordered: dict = {}

    def place(key, path):
        if key in ordered or key in path:
            return
        for other in parts[key]["siblings"]:
            place(other, path | {key})
        ordered[key] = parts[key]

    for key in parts:
        place(key, frozenset())
    return ordered


def _owned(cfg, state: dict, front: dict, parts: dict) -> dict:
    """The parts this campaign handles: unfiled lines, and idea lines its own stamp produced."""
    ideas = None
    out = {}
    for key, part in parts.items():
        if part["entry"]["kind"] == "idea":
            ideas = _fresh_ideas(cfg) if ideas is None else ideas
            markers = _markers(state, front, key)
            if not any(_id_of(t) == part["entry"]["ref"]
                       and t.properties.get("REMAINDER") in markers for t in ideas):
                continue
        out[key] = part
    return out


def _idea_of(rec: dict, part: dict) -> str | None:
    if part["entry"]["kind"] == "idea":
        return part["entry"]["ref"]
    return (rec["parts"].get(part["key"]) or {}).get("idea_id")


# ---- ideas that already hold a part (SPEC-0734) ---------------------------------------------

LISTED_MAX = 40


def _linked(state: dict, epic: str | None, task) -> bool:
    """`task` waits on this campaign's idea or spec, or is under the same epic."""
    own = {Q._canon_id(i) for i in (Q._idea_id_of(state), _spec_id(state)) if i}
    return bool(own & {Q._canon_id(r) for r in Q._idea_after_refs(task)}
                or epic and link_value(task.properties, "EPIC") == epic)


def _written_by_hand(state: dict, part: dict, epic: str | None, tasks: list):
    """The one idea a person already filed for `part`: same project, linked to this work, and its
    heading, or the heading up to a colon, is the part's title. None when there is no such idea or
    more than one."""
    def names(task):
        heading = task.heading or ""
        return {SM._title_key(heading), SM._title_key(heading.partition(":")[0])}

    own = Q._canon_id(Q._idea_id_of(state) or "")
    found = [t for t in tasks
             if (t.properties.get("PROJECT") or "") == part["project"]
             and not t.properties.get("REMAINDER") and Q._canon_id(_id_of(t)) != own
             and (Q.idea_is_open(t) or t.properties.get("SPEC")) and t.state != "DROPPED"
             and part["key"] in names(t) and _linked(state, epic, t)]
    return found[0] if len(found) == 1 else None


def planned_text(cfg, state: dict) -> str | None:
    """For the spec writer: the unfinished ideas linked to this work, with or without a spec, so that
    scope one of them holds is not split off a second time. Nothing for a public request's spec."""
    idea = state.get("idea") or {}
    if idea.get("request_only") or idea.get("source_request"):
        return None
    epic = (idea.get("epic") or "").strip()
    epic = None if epic == NONE else epic or None
    own = Q._canon_id(Q._idea_id_of(state) or "")
    tasks = [t for t in Q._ideas(cfg)
             if (t.properties.get("PROJECT") or "") == _project(state)
             and t.state in ("IDEA", "INCUBATE", "SPECCED")
             and Q._canon_id(_id_of(t)) != own and not FU.is_follow_up(t.properties.get("ORIGIN"))
             and _linked(state, epic, t)]
    if not tasks:
        return None
    # the ideas that wait on this work first, then the newest
    tasks.sort(key=lambda t: (not _linked(state, None, t), -int(_id_of(t).rpartition("-")[2])))
    lines = [f"- {_id_of(t)} — {' '.join((t.heading or '').split())[:200]}"
             + (f" ({t.properties['SPEC']})" if t.properties.get("SPEC") else "")
             for t in tasks[:LISTED_MAX]]
    return ("## Ideas already filed next to this one\n\n"
            "They are planned or being built separately. If one of them holds scope you leave out, "
            "do not describe that scope as a new `## Split remainders` line: write "
            "`- IDEA-NNN — TITLE — SCOPE` with its id, or leave it to Non-goals when it is not a "
            "part of this idea. Do not design what another idea here covers.\n\n"
            + "\n".join(lines))


# ---- filing ---------------------------------------------------------------------------------

def _follow_up(cfg, state: dict, ref: str) -> str | None:
    """SPEC-0818: why no part waits on `ref`, when it is an automatic follow-up."""
    kind = Q.follow_up_ref(cfg, ref, project=_project(state))
    return f"{ref} is a {kind}, an automatic follow-up (SPEC-0818)" if kind else None


def _filed_after(cfg, state: dict, part: dict, parts: dict, rec: dict) -> str:
    """The `:AFTER:` of a part's idea. A spec of another project is left out: a hand requeue
    would resolve it in the wrong one. So is an automatic follow-up (SPEC-0818)."""
    ids = [_idea_of(rec, parts[k]) for k in part["siblings"]]
    ids += [n for n in part["external"]
            if not (n.startswith("SPEC-") and part["project"] != _project(state))]
    return " ".join(i for i in ids if i and not _follow_up(cfg, state, i))


def _file_one(cfg, state: dict, front: dict, part: dict, after: str) -> str:
    title_key, sid = part["key"], _spec_id(state)
    campaign = f" (campaign {state['id']})" if state.get("id") else ""
    summary = f"{part['scope']}\n\nSplit from {sid}{campaign}."
    epic = None
    if part["project"] == _project(state):
        epic = sid if front.get("kind") == "epic" else FU.bare_epic(     # SPEC-0807
            cfg, link_value(front, "parent"), part["project"])
    with OW.org_write_lock(cfg):
        markers = _markers(state, front, title_key)
        tasks = _fresh_ideas(cfg)
        found = next((t for t in tasks
                      if t.properties.get("REMAINDER") in markers), None)
        if found is None:
            found = _written_by_hand(state, part, epic, tasks)
            if found is not None:           # from now on this campaign's part, as if filed here
                OW.set_property(cfg, found, "REMAINDER", f"{sid} {title_key}")
                ORG.invalidate_tasks_cache()
        if found is not None:
            idea_id = _id_of(found)
            if not EX.idea_summary_text(cfg, found):
                EX.set_summary(cfg, idea_id, summary)
            return idea_id
        props = [("REMAINDER", f"{sid} {title_key}")] + ([("AFTER", after)] if after else [])
        _file, _headline, idea_id = OW.add_idea(
            cfg, part["title"], project=part["project"], epic=epic or NONE, extra_props=props)
        ORG.invalidate_tasks_cache()
        EX.set_summary(cfg, idea_id, summary)
    return idea_id


def file_line(cfg, project: str, sid: str, front: dict, entries: list, title: str) -> str:
    """SPEC-0760: the idea of the unfiled line `title` of spec `sid`, filed with no campaign;
    `entries` are the lines its `needs` note may name. ValueError when the line cannot be
    filed."""
    state = {"spec_id": sid, "project": project,
             "idea": {"id": link_value(front, "source_idea")}}
    parts = analyze(state, entries)
    part = parts[SM._title_key(title)]
    if part["held"]:
        raise ValueError(f"malformed line: {part['held']}")
    ideas = _fresh_ideas(cfg)

    def marked(key):
        markers = _markers(state, front, key)
        return next((t for t in ideas if t.properties.get("REMAINDER") in markers), None)

    rec = {"parts": {}}
    for key in part["siblings"]:
        if parts[key]["entry"]["kind"] == "unfiled":
            found = marked(key)
            if found is None and marked(part["key"]) is None:
                raise ValueError(f"{part['title']} needs {parts[key]['title']}, which is not "
                                 "filed; file that first")
            rec["parts"][key] = {"idea_id": found and _id_of(found)}
    return _file_one(cfg, state, front, part, _filed_after(cfg, state, part, parts, rec))


def file(cfg, state: dict, front: dict, parts: dict, keys, rec: dict) -> None:
    """One idea per unfiled line among `keys`, recorded in `rec` (saved after each)."""
    for key in parts:                       # `parts` is ordered: siblings first
        part = parts[key]
        if key not in keys or part["entry"]["kind"] != "unfiled":
            continue
        slot = _slot(rec, key, part["title"])
        slot["title"] = part["title"]
        if slot["skipped"]:
            continue
        after = _filed_after(cfg, state, part, parts, rec)
        try:
            slot["idea_id"] = _file_one(cfg, state, front, part, after)
            slot.setdefault("after", after)
            slot["error"] = None
        except Exception as e:              # noqa: BLE001 — recorded, reported and retried
            slot["error"] = f"not filed: {e}"
        _save(cfg, state["id"], rec)


# ---- queueing -------------------------------------------------------------------------------

def _spec_need(cfg, state: dict, spec_id: str) -> str | None:
    """What a part in another project waits on for a spec of the parent's project."""
    for camp in Q._campaigns(cfg, project=_project(state), spec_id=spec_id):
        if camp.get("state") != "ABANDONED":
            return camp["id"]
    try:
        text = Q._project_spec_path(cfg, spec_id, _project(state)).read_text(encoding="utf-8")
    except (OSError, ValueError, KeyError):
        raise ValueError(f"needs {spec_id}: not found")
    if str(_front(text).get("status") or "") == "done":
        return None
    raise ValueError(f"needs {spec_id}, which has no campaign and is not done")


def _queue_one(cfg, state: dict, part: dict, parts: dict, rec: dict) -> dict | None:
    """Queue one part; None when it is skipped for good. Raises on a failure."""
    slot = rec["parts"][part["key"]]
    idea_id = slot["idea_id"]
    task = next((t for t in _fresh_ideas(cfg) if _id_of(t) == idea_id), None)
    if task is None:
        raise ValueError(f"unknown idea {idea_id}")
    had = [c for c in store.list_campaigns(cfg, include_terminal=True)
           if c.get("kind") == "idea"
           and Q._canon_id(Q._idea_id_of(c) or "") == Q._canon_id(idea_id)]
    if had or (task.properties.get("SPEC") or "").strip() or not Q.idea_is_open(task):
        slot.update(skipped=True, error=None, campaign=had[0]["id"] if had else None)
        return None
    after = [state["id"]] if part["this"] else []
    for key in part["siblings"]:
        other = _idea_of(rec, parts[key])
        if not other:
            raise ValueError(f"needs {parts[key]['title']}, which has no idea")
        after.append(other)
    for need in part["external"]:
        if need.startswith("SPEC-") and part["project"] != _project(state) \
                and not _follow_up(cfg, state, need):
            need = _spec_need(cfg, state, need)
        if need:
            after.append(need)
    left = {ref: why for ref in after if (why := _follow_up(cfg, state, ref))}   # SPEC-0818
    after = [ref for ref in after if ref not in left]
    # the merged text may need less, or more, than the line did when the idea was filed
    want = _filed_after(cfg, state, part, parts, rec)
    have = task.properties.get("AFTER") or ""
    if slot.get("after") is not None and want != slot["after"] and have == slot["after"]:
        if want:
            OW.set_property(cfg, task, "AFTER", want)
        else:
            OW.clear_property(cfg, task, "AFTER")
        slot["after"] = want
        ORG.invalidate_tasks_cache()
    links = ID.LinksIndex(cfg)                                          # SPEC-0730
    plan = Q.plan_add_idea(
        cfg, idea_id, links_index=links, project=part["project"], after=after, by="queue",
        priority=state.get("priority") or Q.PRIORITY_DEFAULT,
        priority_from={k: state[k] for k in ("priority_set",) if k in state},   # SPEC-0669
        lean_request=state.get("lean_request"), cohort=state.get("cohort"),
        # SPEC-0726: an idea with no epic records that; a Breakdown line is one (SPEC-0730)
        set_epic=None if raw_value(task.properties, "EPIC")
        or ID.idea_epic_sources(links.get(), task, "") else NONE)
    Q.apply_add_idea(cfg, plan, by="queue", links_index=links)
    slot.update(campaign=plan["campaign"], error=None)
    left_out = [*left.values(), *(plan.get("after_left_out") or ())]
    return {"idea_id": idea_id, "campaign": plan["campaign"], "after": after,
            **({"left_out": left_out} if left_out else {})}


def _pending(slot: dict | None) -> bool:
    return not slot or not (slot.get("campaign") or slot.get("skipped"))


def _queue(cfg, state: dict, parts: dict, keys, rec: dict) -> list[dict]:
    queued = []
    for key, part in parts.items():
        if key not in keys or part["held"]:
            continue
        slot = rec["parts"].get(key)
        if not slot or not slot.get("idea_id") or not _pending(slot):
            continue
        try:
            done = _queue_one(cfg, state, part, parts, rec)
            if done:
                queued.append(done)
        except Exception as e:              # noqa: BLE001 — recorded, reported and retried
            slot["error"] = f"not queued: {e}"
        _save(cfg, state["id"], rec)
    return queued


def _file_and_queue(cfg, state: dict, front: dict, parts: dict, keys, rec: dict):
    """`(queued, failed)` after filing and queueing the pending parts among `keys`."""
    keys = [k for k in keys if _pending(rec["parts"].get(k))]
    file(cfg, state, front, parts, keys, rec)
    for key in keys:
        part = parts[key]
        slot = _slot(rec, key, part["title"])
        slot["title"] = part["title"]
        slot["idea_id"] = _idea_of(rec, part)
        slot["held"] = bool(part["held"])
        if part["held"] and slot["idea_id"]:
            slot["error"] = f"not queued: {part['held']}"
    queued = _queue(cfg, state, parts, keys, rec)
    failed = [{"key": k, "title": parts[k]["title"], "idea_id": rec["parts"][k]["idea_id"],
               "error": rec["parts"][k]["error"]}
              for k in keys if rec["parts"][k]["error"]]
    return queued, failed


# ---- telling the person ---------------------------------------------------------------------

def _waits(after: list) -> str:
    return "after " + ", ".join(after) if after else "no wait"


def _report(cfg, state: dict, when: str, queued: list, failed: list, rec: dict,
            prior: dict, events: list, unstamped=()) -> None:
    """One event and one `normal` notification for a step that queued or failed; a retry only
    when it queued or an error changed. One `major` finding per failed part."""
    changed = [f for f in failed if prior.get(f["key"]) != f["error"]]
    if when == "retry":
        if not (queued or changed):
            return
    elif not (queued or failed or unstamped):
        return
    for f in failed:
        slot = rec["parts"][f["key"]]
        if not slot.get("finding"):
            slot["finding"] = True
            events.append(("finding", {
                "persona": "close", "severity": "major", "gate": "bookkeeping",
                "title": f"split remainder not filed or queued: {f['title']}",
                "detail": f["error"], "files": []}))
    failures = [{k: f[k] for k in ("title", "idea_id", "error")} for f in failed]
    events.append(("remainders_queued", {"when": when, "queued": queued, "failed": failures}))
    sid = _spec_id(state)
    text = [f"Split remainders of {sid}."]
    if queued:
        text.append("Queued: " + "; ".join(
            f"{q['idea_id']} ({_waits(q['after'])}"
            + "".join(f"; left out: {why}" for why in q.get("left_out") or ()) + ")"
            for q in queued) + ".")
    if failures:
        text.append("Failed: " + "; ".join(
            f"{f['idea_id'] or f['title']}: {f['error']}" for f in failures) + ".")
    if unstamped:
        text.append("Write the id on the line: " + "; ".join(
            f"{i} — {t}" for i, t in unstamped) + ".")
    _notify(cfg, state, " ".join(text))


def _notify(cfg, state: dict, text: str) -> None:
    sid = _spec_id(state)
    ESC.notify(cfg, {"id": sid, "campaign": state["id"], "question": text,
                     "recommendation": None},
               title=f"nw: {sid} split remainders", urgency="normal")


def _errors(rec: dict) -> dict:
    return {k: p.get("error") for k, p in rec["parts"].items()}


# ---- the steps ------------------------------------------------------------------------------

def _accepted_text(cfg, state: dict) -> str | None:
    """The accepted spec: the open-time copy `spec_guard` trusts, else the worktree spec."""
    copy = store.campaign_dir(cfg, state["id"]) / CL.SPEC_AT_OPEN
    if CL._spec_at_open_trusted(cfg, state, copy):
        path = copy
    else:
        repo = state.get("repo") or {}
        path = Path(repo.get("worktree") or "") / state["spec"]["rel_path"]
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _early(cfg, state: dict, when: str, events: list) -> None:
    """File and queue the parts that need nothing from this spec."""
    with store.remainders_lock(cfg, state["id"]):
        rec = load(cfg, state["id"])
        text = _accepted_text(cfg, state)
        if text is None:
            return
        front = _front(text)
        parts = analyze(state, SM.parse_remainders(SM.split_frontmatter(text)[1])[0])
        owned = _owned(cfg, state, front, parts)
        keys = [k for k, p in owned.items() if p["independent"]]
        if when == "retry":                 # only what an earlier step recorded
            keys = [k for k in keys if k in rec["parts"]]
        prior = _errors(rec)
        queued, failed = _file_and_queue(cfg, state, front, parts, keys, rec)
        rec["early_done"] = True
        _save(cfg, state["id"], rec)
        _report(cfg, state, when, queued, failed, rec, prior, events)
        _save(cfg, state["id"], rec)


def close_step(cfg, state: dict, worktree, rel: str) -> None:
    """In `prepare_close`: file every unfiled line of the worktree spec and write the id on it.
    Never blocks the close. The id is on disk in the record before the spec is edited, so an
    interrupted or discarded close still passes `spec_guard`."""
    if not eligible(state):
        return
    path = Path(worktree) / rel
    try:
        with store.remainders_lock(cfg, state["id"]):
            text = path.read_bytes().decode("utf-8")
            plain = text.replace("\r\n", "\n")
            front = _front(plain)
            entries = SM.parse_remainders(SM.split_frontmatter(plain)[1])[0]
            parts = analyze(state, entries)
            keys = [k for k, p in parts.items() if p["entry"]["kind"] == "unfiled"]
            if not keys:
                return
            rec = load(cfg, state["id"])
            file(cfg, state, front, parts, keys, rec)
            ids = {k: rec["parts"][k]["idea_id"] for k in keys
                   if k in rec["parts"] and rec["parts"][k]["idea_id"]}
            for key, idea_id in ids.items():
                rec["parts"][key]["stamped"] = idea_id
            _save(cfg, state["id"], rec)
            try:
                path.write_bytes(_stamp(text, ids).encode("utf-8"))
            except OSError as e:
                for key in ids:
                    rec["parts"][key]["error"] = f"line not written: {e}"
                _save(cfg, state["id"], rec)
    except Exception as e:                  # noqa: BLE001 — the merge step files what is left
        Q.journal(cfg, "remainders_failed", campaign=state.get("id"), error=str(e))


def _stamp(text: str, ids: dict) -> str:
    """`text` with `ids[title key] — ` written on the unfiled lines of the section."""
    lines = text.splitlines(keepends=True)
    inside, bullets = False, []             # [line index, joined block]
    for i, line in enumerate(lines):
        bare = line.rstrip("\r\n")
        if bare.startswith("## "):
            inside = bare.strip() == "## Split remainders"
        elif inside and bare.strip():
            if bare[0].isspace() and bullets:
                bullets[-1][1] += " " + bare.strip()
            else:
                bullets.append([i, bare.strip()])
    for i, block in bullets:
        entry = SM._parse_remainder(block) if block.startswith("- ") else None
        if isinstance(entry, dict) and entry["kind"] == "unfiled":
            idea_id = ids.get(SM._title_key(entry["title"]))
            if idea_id:
                lines[i] = f"- {idea_id} — {lines[i][2:]}"
    return "".join(lines)


def _merged_text(cfg, state: dict) -> str | None:
    """The spec at `close.merged_sha`, fetching the base when the commit is not here yet."""
    sha = (state.get("close") or {}).get("merged_sha")
    repo = state.get("repo") or {}
    root, rel = repo.get("root"), state["spec"]["rel_path"]
    if not sha or not root:
        return None

    if git.git(root, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode != 0:
        try:
            c = CL._close_cfg(state, P.project_config(cfg, _project(state)))
            git_net.fetch(cfg, root, c["remote"], c["base"])
        except git_net.SignInBlocked:
            raise                           # SPEC-0859: nothing to do until it is lifted
        except Exception:                   # noqa: BLE001 — reported as unreadable below
            return None
    r = git.git(root, "show", f"{sha}:{rel}", check=False, binary=True)
    return r.stdout.decode("utf-8").replace("\r\n", "\n") if r.returncode == 0 else None


def on_merged(cfg, state: dict, events: list, *, when: str = "merge") -> None:
    """Queue every part of a `MERGED` campaign that is not queued yet, from the merged spec.
    Never raises: `merge_pending` stays set and the tick retries."""
    if not eligible(state):
        return
    try:
        with store.remainders_lock(cfg, state["id"]):
            try:
                _on_merged(cfg, state, events, when)
            except git_net.SignInBlocked:   # SPEC-0859: nothing to report, the tick retries
                raise
            except Exception as e:          # noqa: BLE001 — never block a finished merge
                _merge_failed(cfg, state, events, when, str(e) or type(e).__name__)
    except git_net.SignInBlocked:           # SPEC-0859: `merge_pending` stays set
        pass
    except Exception as e:                  # noqa: BLE001 — the record itself cannot be used
        events.append(("finding", _not_queued(str(e) or type(e).__name__)))


def _not_queued(detail: str) -> dict:
    return {"persona": "close", "severity": "major", "gate": "bookkeeping",
            "title": "split remainders not queued", "detail": detail, "files": []}


def _merge_failed(cfg, state: dict, events: list, when: str, error: str) -> None:
    """The merge step could not run at all. Told once per error text (`read_error`), so the
    ticks that retry it stay quiet."""
    rec = load(cfg, state["id"])
    if rec.get("read_error") == error:
        return
    rec["read_error"] = error
    _save(cfg, state["id"], rec)
    events.append(("finding", _not_queued(error)))
    sid = _spec_id(state)
    events.append(("remainders_queued", {"when": when, "queued": [], "failed": [
        {"title": sid, "idea_id": None, "error": error}]}))
    _notify(cfg, state, f"Split remainders of {sid}. Failed: {error}.")


def _on_merged(cfg, state: dict, events: list, when: str) -> None:
    cid = state["id"]
    rec = load(cfg, cid)
    rec["merge_pending"] = True
    _save(cfg, cid, rec)
    text = _merged_text(cfg, state)
    if text is None:
        raise ValueError(f"cannot read {state['spec']['rel_path']} at "
                         f"{(state.get('close') or {}).get('merged_sha')}")
    front = _front(text)
    parts = analyze(state, SM.parse_remainders(SM.split_frontmatter(text)[1])[0])
    owned = _owned(cfg, state, front, parts)
    for key, slot in rec["parts"].items():
        if key not in owned and not slot.get("campaign"):
            slot.update(skipped=True, error=None)       # dropped or deferred before the merge
    prior = _errors(rec)
    queued, failed = _file_and_queue(cfg, state, front, parts, list(owned), rec)
    rec["merge_pending"] = False
    rec.pop("read_error", None)
    _save(cfg, cid, rec)
    unstamped = [(rec["parts"][k]["idea_id"], p["title"]) for k, p in owned.items()
                 if p["entry"]["kind"] == "unfiled" and (rec["parts"].get(k) or {}).get("idea_id")]
    _report(cfg, state, when, queued, failed, rec, prior, events, unstamped)
    _save(cfg, cid, rec)


def _due(cfg, state: dict) -> str | None:
    """Which tick work a campaign has: `start`, `retry` (live parent), `merged`, or none."""
    st = state.get("state")
    if st == "ABANDONED" or not eligible(state):
        return None
    has_record = _path(cfg, state["id"]).is_file()
    if not has_record:
        return "start" if st == "IMPLEMENTING" else None
    rec = load(cfg, state["id"])
    if st == "IMPLEMENTING" and not rec.get("early_done"):
        return "start"
    pending = any(_pending(p) and not p.get("held") for p in rec["parts"].values())
    if st == "MERGED":
        return "merged" if pending or rec.get("merge_pending") else None
    return "retry" if pending else None


def settle_remainders(cfg) -> list[tuple[str, str]]:
    """The tick step: queue the independent parts of an implementing campaign, and retry what
    failed. One campaign's error never stops the others; returns `(campaign, error)` pairs."""
    errors: list = []
    for st in store.list_campaigns(cfg, include_terminal=True):
        cid = st.get("id")
        try:
            if not _due(cfg, st):
                continue
            with store.item_lock(cfg, cid):
                st = store.read_state(cfg, cid)
                due = _due(cfg, st)
                events: list = []
                if due == "merged":
                    on_merged(cfg, st, events, when="retry")
                elif due:
                    _early(cfg, st, due, events)
                for etype, payload in events:
                    store.append_event(cfg, cid, etype, payload)
        except Exception as e:              # noqa: BLE001 — the others still get theirs
            errors.append((cid, f"{type(e).__name__}: {e}"))
    return errors
