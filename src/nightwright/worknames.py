"""SPEC-0682: how a piece of work is named on screen — project tag, then `IDEA-n / SPEC-n`.

The ids come from `identity.py` only. Renderers stay free of `cfg`: a command puts the names on
its payload rows (`Namer.annotate`) after any `--json` output, and `row_names` reads them back."""
from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path

from rich.text import Text

from . import identity as I
from .org_write import PERSONA_ENV

STACK_BELOW = 120
SLOT_COLORS = ("#96dee5", "#8296dc", "#efc0a6", "#e7f7aa", "#71c0fb", "#d5a1c8", "#99999a",
               "#e4f0fe")            # docs/design/project-identity, dark values, slots 1..8
_SEED = {"Meta-Tools": 1, "boardwright": 2, "comfort-assistant": 3, "RatosBar": 4}
_COLORS_SCHEMA = "nw.projectcolors.v1"
_NO_VALUE = (None, "", "—", "?", I.NONE, I.UNKNOWN, I.CONFLICT)
_BREAKS = "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"       # what `str.splitlines` breaks on
_ESCAPES = str.maketrans({c: c.encode("unicode_escape").decode("ascii") for c in _BREAKS})


def one_line(text: str) -> str:
    """SPEC-0876: `text` with every line break written as its backslash escape."""
    return text.translate(_ESCAPES)


def work_name(names: dict, *, stacked: bool = False, fallback: str = "") -> str:
    """`IDEA-n / SPEC-n`, idea first, saying which number is missing; a merge or a repair keeps
    `fallback`, its present name."""
    if names.get("kind") in ("merge", "repair"):
        return fallback
    idea, spec = names.get("idea_id"), names.get("spec_id")
    return ("\n" if stacked else " / ").join((
        "no idea" if idea in _NO_VALUE else str(idea),
        "no spec yet" if spec in _NO_VALUE else str(spec)))


def plain_name(names: dict) -> str:
    """SPEC-0693: `<project> <work name>` on one line, no color; a merge or a repair keeps its
    present name (`label`)."""
    project = names.get("project")
    work = work_name(names, fallback=str(names.get("label") or names.get("kind") or ""))
    return f"{'no project' if project in _NO_VALUE else project} {work}".rstrip()


def message_names(cfg, state=None, *, project=None, campaign=None, spec_id=None,
                  idea_id=None) -> dict:
    """SPEC-0693: the names a message carries, from a campaign state, a campaign id or bare ids.
    Never raises: on any failure it keeps what the arguments or the state carry."""
    try:
        from .agentic import queue as Q, store
        if state is None and campaign:
            try:
                state = store.read_state(cfg, campaign)
            except (OSError, ValueError, KeyError):
                state = None
        if state and I._campaign_kind(state) != "work":     # no links to look up (no rebuild)
            names = I.names_of_campaign({"specs": {}, "ideas": {}}, state)
            return {**names, "label": Q.campaign_label(state)}
        if state:
            project = state.get("project") or project or I.INTERNAL_PROJECT
            spec_id = state.get("spec_id") or spec_id
            idea_id = (state.get("idea") or {}).get("id") or idea_id
        known = (project, spec_id) if spec_id else (idea_id or None)
        links = I.link_map(cfg, known=known)
        if state:
            return {**I.names_of_campaign(links, {**state, "project": project}), "label": None}
        if spec_id:
            names = I.names_of_spec(links, project or I.INTERNAL_PROJECT, spec_id)
            if names["idea_id"] == I.UNKNOWN and idea_id:
                names["idea_id"] = idea_id
            return names
        if idea_id:
            found = I.names_of_idea(links, idea_id)
            if found:
                return found[0]
    except Exception:                                   # noqa: BLE001 - a name never fails a message
        pass
    try:
        state = state or {}
        project = project or state.get("project")
        spec_id = spec_id or state.get("spec_id")
        idea_id = idea_id or (state.get("idea") or {}).get("id")
    except (AttributeError, TypeError):
        pass
    return {"project": project or I.UNKNOWN, "kind": "work", "idea_id": idea_id or I.UNKNOWN,
            "spec_id": spec_id or I.UNKNOWN}


def campaign_ref(cfg, cid: str, state=None, **kw) -> str:
    """`<campaign id> (<project> IDEA-n / SPEC-n)`; the id stays, commands need it. The bare
    id when nothing is on record."""
    found = resolve(message_names(cfg, state, campaign=cid, **kw), cid)
    return f"{cid} ({plain_name(found)})" if found else cid


class Cached:
    """`names(campaign_id)` for line formatters: once per campaign until `clear` (a command or a
    poll)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._done: dict = {}

    def __call__(self, cid: str) -> dict:
        if cid not in self._done:
            self._done[cid] = message_names(self.cfg, campaign=cid)
        return self._done[cid]

    def clear(self) -> None:
        self._done.clear()


def resolve(names, cid) -> dict | None:
    """A formatter's optional `names` argument: the dict itself, or a function of the campaign."""
    if not cid or names is None:
        return None
    found = names(cid) if callable(names) else names
    if found and all(found.get(k) == I.UNKNOWN for k in ("project", "idea_id", "spec_id")):
        return None                             # nothing behind it: no invented name
    return found


# ---- project colors ----------------------------------------------------------------------------

def _stored_slots(path: Path):
    """The file's slots, the seed for a new file, None for one that cannot be read."""
    try:
        slots = json.loads(path.read_text(encoding="utf-8"))["slots"]
        return dict(slots)
    except FileNotFoundError:
        return dict(_SEED)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _stored(slots: dict, project: str) -> int | None:
    """The project's slot as an int; None for none or a value outside 1..8 (a hand edit)."""
    value = slots.get(project)
    return int(value) if value in range(1, 9) else None


def _free_slot(slots: dict) -> int:
    used = Counter(v for v in slots.values() if v in range(1, 9))
    return min(range(1, 9), key=lambda n: (used[n], n))


def project_slot(cfg, project: str) -> int:
    """The project's stored color slot (1..8), assigned on first sight. A damaged or unwritable
    file is left alone, and a persona run (SPEC-0272) writes nothing."""
    from .agentic import store
    path = Path(cfg["data_dir"]) / "project-colors.json"
    slots = _stored_slots(path)
    if slots and path.exists() and _stored(slots, project):
        return _stored(slots, project)
    if os.environ.get(PERSONA_ENV) == "1":
        slots = slots or _SEED
        return _stored(slots, project) or _free_slot(slots)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with store._flocked(path.with_name(path.name + ".lock")):
            slots = _stored_slots(path)
            if slots is None:
                return _SEED.get(project) or _free_slot(_SEED)
            if not _stored(slots, project):
                slots[project] = _free_slot(slots)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"schema": _COLORS_SCHEMA, "slots": slots}, indent=1),
                           encoding="utf-8")
            os.replace(tmp, path)
            return _stored(slots, project)
    except OSError:
        return _stored(slots or {}, project) or _free_slot(slots or _SEED)


def _data_dir():
    from . import paths
    return paths.data_dir()                         # where the config's `data_dir` comes from


def project_tag(project, *, cfg=None, plain=False) -> Text:
    """The full project name, filled with its stored color; `no project` uncolored, and no
    color under `NO_COLOR` or in plain output."""
    if project in _NO_VALUE:
        return Text("no project")
    if plain or os.environ.get("NO_COLOR"):
        return Text(str(project))
    if cfg is None:
        cfg = {"data_dir": _data_dir()}
    return Text(str(project), style=f"black on {SLOT_COLORS[project_slot(cfg, str(project)) - 1]}")


# ---- rows ----------------------------------------------------------------------------------------

def _row_state(row: dict) -> dict:
    return {"project": row.get("project"), "kind": row.get("kind"), "spec_id": row.get("spec_id"),
            "idea": {"id": row.get("idea_id") or (row.get("idea") or {}).get("id")}}


def row_names(row: dict) -> dict:
    """The names `Namer` put on the row, else what the row itself carries (a row from another
    host)."""
    if "_names" in row:
        return row["_names"]
    state = _row_state(row)
    return {"project": row.get("project"), "kind": I._campaign_kind(state),
            "idea_id": state["idea"]["id"], "spec_id": row.get("spec_id"),
            "label": row.get("label")}


def name_of(row: dict, *, stacked: bool = False) -> str:
    names = row_names(row)
    return work_name(names, stacked=stacked, fallback=str(names.get("label") or ""))


def row_tag(row: dict) -> Text:
    return project_tag(row_names(row).get("project") or row.get("project"))


def name_lines(found: list, *, stacked: bool = False) -> list[str]:
    """One line per spec of an idea; stacked, the idea id appears once."""
    lines: list = []
    for names in found:
        parts = work_name(names, stacked=stacked).split("\n")
        lines += [p for p in parts if not (stacked and p in lines)]
    return lines


def identity_cell(row: dict, *, stacked: bool, tag: bool = False) -> Text:
    """Campaign id and work name; with `tag` (no heading carries the project) the tag leads."""
    out = Text()
    if tag:
        out.append_text(row_tag(row))
        out.append("\n")
    out.append(str(row.get("campaign") or row.get("id") or ""))
    name = name_of(row, stacked=stacked)
    if name:
        out.append("\n" + name, style="dim")
    if row.get("kind") == "split":                                      # SPEC-0290
        out.append("\nsplit", style="dim")
    return out


def tagged(names: dict, *, cfg=None, stacked: bool = False) -> Text:
    """SPEC-0693: the colored project tag, then the work name. Ready names carry their `tag`."""
    ready = names.get("tag")
    out = ready.copy() if ready is not None else project_tag(names.get("project"), cfg=cfg)
    work = work_name(names, stacked=stacked,
                     fallback=str(names.get("label") or names.get("kind") or ""))
    out.append("\n" if stacked else " ")
    out.append(work, style="")
    return out


def tag_and_name(names: dict, *, stacked: bool = False) -> Text:
    """Ready names as Text; only the tag without work behind it, nothing for none."""
    if not names:
        return Text()
    if "kind" not in names:
        return names["tag"].copy()
    return tagged(names, stacked=stacked)


def campaign_cell(namer, cid, *, stacked: bool) -> Text:
    """SPEC-0693: tag, campaign id and name for a table that names a campaign."""
    names = namer.known(cid)
    if names is None:                                    # nothing behind it: no invented name
        return Text(str(cid))
    return identity_cell({"campaign": cid, "_names": names}, stacked=stacked, tag=True)


def record_names(cfg, rec: dict) -> dict:
    """SPEC-0693: the names an escalation record carries by itself, for a campaign that is gone or
    a question without one (SPEC-0704): its project, idea and spec, only the tag without an idea
    or a spec, nothing without any. What the record says wins over the links."""
    project = rec.get("project")
    if rec.get("spec_id") or rec.get("idea_id"):
        names = message_names(cfg, project=project, spec_id=rec.get("spec_id"),
                              idea_id=rec.get("idea_id"))
        names = {**names, **{k: rec[k] for k in ("project", "idea_id", "spec_id") if rec.get(k)}}
        return {**names, "tag": project_tag(names.get("project"), cfg=cfg)}
    return {"tag": project_tag(project, cfg=cfg)} if project else {}


def grouped(pairs: list, column: str = "campaign") -> list[dict]:
    """`(source row, table row)` pairs as table rows under one heading row per project, groups in
    the order of their first row."""
    groups: dict = {}
    for src, row in pairs:
        project = row_names(src).get("project") or src.get("project")
        groups.setdefault(None if project in _NO_VALUE else project, []).append(row)
    out = []
    for project, rows in groups.items():
        out.append({column: project_tag(project), "_heading": True})
        out.extend(rows)
    return out


class Namer:
    """Names for one command's rows, over one link map."""

    def __init__(self, cfg, links=None):
        self.cfg = cfg
        self.links = I.link_map(cfg) if links is None else links
        self._done: dict = {}

    def campaign(self, cid: str, row: dict | None = None) -> dict:
        if cid not in self._done:
            from .agentic import queue as Q, store
            try:
                state = store.read_state(self.cfg, cid)
            except (OSError, ValueError, KeyError):
                state = _row_state(row or {})
            label = Q.campaign_label(state) if state.get("kind") else (row or {}).get("label")
            self._done[cid] = {**I.names_of_campaign(self.links, state), "label": label}
        return self._done[cid]

    def known(self, cid: str) -> dict | None:
        """`campaign`'s names, or None for a campaign with no readable state."""
        from .agentic import store
        return None if store.campaign_state(self.cfg, cid) is None else self.campaign(cid)

    def spec(self, project, spec_id) -> dict:
        """A spec id seen from `project`: a bare `SPEC-NNNN` without one is internal, a
        `PROJ-NNNN` is found across projects."""
        sid = I._canon(spec_id)
        if f"{project}\t{sid}" not in self.links["specs"]:
            owners = [k.split("\t")[0] for k in self.links["specs"] if k.split("\t")[1] == sid]
            if sid.startswith("SPEC-"):
                project = project or I.INTERNAL_PROJECT
            elif owners:
                project = owners[0]
        return I.names_of_spec(self.links, project, sid)

    def idea(self, idea_id, project=None, created=None) -> list[dict]:
        """One entry per spec of the idea; an unreadable idea keeps its id, and a heading
        without one reads as having neither number."""
        found = I.names_of_idea(self.links, idea_id, created) if idea_id else []
        return found or [{"project": project, "kind": "work", "idea_id": idea_id or None,
                          "spec_id": I.UNKNOWN}]

    def ref(self, ref: str, project=None) -> dict:
        """What a `waiting on` entry names: an idea, a spec or a campaign."""
        if I._IDEA_RE.match(ref):
            return I.names_of_wait(self.links, ref) or self.idea(ref)[0]
        if I._ID_RE.match(ref):
            return self.spec(project, ref)
        return self.campaign(ref, {"label": ref})

    def annotate(self, rows: list) -> list:
        """Put `_names` on each local row, and `_refs` for what it waits on."""
        from .agentic import queue as Q
        for row in rows:
            cid = row.get("campaign") or row.get("id")
            if row.get("host") or not cid:
                continue
            row["_names"] = self.campaign(cid, row)
            blocked = list(row.get("blocked_by") or [])
            blocked += list((row.get("backlog") or {}).get("blocked_by") or [])
            project = row["_names"].get("project")
            row["_refs"] = {i: self.ref(i, project) for i in Q.waiting_on_ids(blocked)}
        return rows
