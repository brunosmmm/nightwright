"""SPEC-0741: queue order suggestions from known facts. Pure: the facts of `ordering_facts` in,
suggestions and notices out. No file, git, config or clock access.

Facts: `{"campaigns": {id: entry}, "modes": {project: "suggest"|"off"}, "generated": {project:
[path]}}`. An entry holds `id`, `state`, `kind`, `project`, `order` (the queue's admission key),
`spec_id`, `idea` (`{"id"}`), `after`, `after_removed`, `depends_on`, `diff`, `added`, `named`,
`text`, `remainders` (`{title, ref, spec_id, campaign, built}`) and `aliases` (the other idea ids
whose `:SPEC:` names its spec)."""
from __future__ import annotations

import hashlib
import json
import re

from . import provenance as PV

QUEUED, PARKED, MERGED = "QUEUED", "PARKED", "MERGED"
#: admission does not read `after` for these, so a suggested wait would hold nothing
NO_WAIT_KINDS = ("merge", "fixforward", "revert")
HUB_OVER = 3                    # a hub file is in the diff or named of more campaigns than this
FILES_SHOWN = 5
_SPEC_LIKE_RE = re.compile(r"^(?!IDEA-)[A-Z][A-Z0-9]*-\d+$")


# ---- the prerequisite graph -------------------------------------------------------------------

def _idea(entry: dict) -> str | None:
    return (entry.get("idea") or {}).get("id")


def names(entry: dict) -> set[str]:
    """The ids a campaign goes by, upper case."""
    ids = (entry.get("id"), entry.get("spec_id"), _idea(entry), *(entry.get("aliases") or ()))
    return {str(i).upper() for i in ids if i}


def refs(entry: dict) -> list[str]:
    """Every prerequisite id of a campaign: `after` entries, then the spec's `depends_on`."""
    out = [e.get("ref") if isinstance(e, dict) else e for e in entry.get("after") or []]
    return [str(r) for r in out + list(entry.get("depends_on") or []) if r]


def resolve(campaigns: dict, ref, project, own=None) -> str | None:
    """The campaign `ref` (a campaign, spec or idea id) means for a campaign of `project`: the
    idea's own campaign before one that only builds its spec, as `after_met` reads it, then a live
    one before a merged one, then the newest. An idea or campaign id is also looked up in other
    projects (SPEC-0702), a spec id is not. None when no campaign answers."""
    want = str(ref).upper()
    hits = [e for cid, e in campaigns.items() if cid != own and want in names(e)]
    mine = [e for e in hits if e.get("project") == project]
    if not mine and not _SPEC_LIKE_RE.match(want):
        mine = hits
    if not mine:
        return None
    return max(mine, key=lambda e: (want not in {str(a).upper() for a in e.get("aliases") or ()},
                                    e.get("state") != MERGED, tuple(e.get("order") or ())[1:],
                                    e["id"]))["id"]


def _node(campaigns: dict, ref, project, own=None) -> str:
    return resolve(campaigns, ref, project, own) or f"ref:{str(ref).upper()}"


def _graph(campaigns: dict) -> dict:
    return {cid: {_node(campaigns, r, e.get("project"), cid) for r in refs(e)}
            for cid, e in campaigns.items()}


def _reach(graph: dict, start: str) -> set:
    """Every node `start` waits for, directly or indirectly."""
    seen, todo = set(), [start]
    while todo:
        for nxt in graph.get(todo.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen


# ---- files and text ---------------------------------------------------------------------------

def _excluded(path: str, generated) -> bool:
    return (path.startswith("docs/specs/") or path == "docs/LEDGER.md"
            or any(path == g or (g.endswith("/") and path.startswith(g)) for g in generated))


def _files(facts: dict) -> dict:
    """`{id: (diff, added, named)}` of the live campaigns, without specs, ledger, generated and
    hub files."""
    generated = facts.get("generated") or {}
    live = {cid: e for cid, e in facts["campaigns"].items() if e.get("state") != MERGED}
    out = {cid: tuple({p for p in e.get(key) or ()
                       if not _excluded(p, generated.get(e.get("project")) or ())}
                      for key in ("diff", "added", "named"))
           for cid, e in live.items()}
    uses: dict = {}
    for cid, (diff, _added, named) in out.items():
        for path in diff | named:
            key = (live[cid].get("project"), path)
            uses[key] = uses.get(key, 0) + 1
    hubs = {key for key, n in uses.items() if n > HUB_OVER}
    return {cid: tuple({p for p in part if (live[cid].get("project"), p) not in hubs}
                       for part in parts)
            for cid, parts in out.items()}


def matchable(text: str) -> str:
    """`text` without what names a part to exclude it: the Non-goals and Split remainders, their
    subheadings included."""
    out, skipped, label = [], 0, False          # `skipped`: the level of the skipped heading
    for line in (text or "").splitlines():
        heading = re.match(r"^(#{2,})\s+(.*?)\s*$", line)
        bold = re.match(r"^\*\*(.+?)\*\*", line)
        if heading:
            depth = len(heading.group(1))
            if not skipped or depth <= skipped:
                skipped = depth if heading.group(2).lower() in (
                    "non-goals", "split remainders") else 0
            label = False
        elif bold:
            label = bold.group(1).strip(" :").lower() == "non-goals"
        if not (skipped or label):
            out.append(line)
    return "\n".join(out)


def _squash(text: str) -> str:
    return " ".join(str(text).split()).casefold()


def _mentions(text: str, needle: str, edge: str = r"\w") -> bool:
    return bool(needle and re.search(rf"(?<!{edge}){re.escape(_squash(needle))}(?!{edge})", text))


def _listed(items) -> str:
    items = list(items)
    more = len(items) - FILES_SHOWN
    return ", ".join(items[:FILES_SHOWN]) + (f" (+{more} more)" if more > 0 else "")


# ---- results ----------------------------------------------------------------------------------

def result_id(rule: str, project, target: str, other: str, deciding) -> str:
    blob = json.dumps([rule, project, target, other, deciding], ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def _result(rule, entry, other, deciding, reason, *, ref=None, never_automatic=False) -> dict:
    target = entry["id"]
    return {"id": result_id(rule, entry.get("project"), target, other, deciding), "rule": rule,
            "project": entry.get("project"), "target": target, "other": other,
            "edit": {"add_wait": {"campaign": target, "ref": ref}} if ref else None,
            "reason": reason, "never_automatic": never_automatic}


def _wait_ref(other: dict, entry: dict) -> str:
    """The `after` entry that makes `entry` wait for `other`: its idea, spec or campaign id."""
    own = names(entry)
    return next((r for r in (_idea(other), other.get("spec_id"))
                 if r and str(r).upper() not in own), other["id"])


def _removed(entry: dict, waited: dict) -> bool:
    """`edit_locked` under every idea id either campaign goes by."""
    def forms(c):
        return [c] + [{**c, "idea": {"id": a}} for a in c.get("aliases") or ()]
    return any(PV.edit_locked(a, b, "add_wait") for a in forms(entry) for b in forms(waited))


# ---- the rules --------------------------------------------------------------------------------
# Each yields `(needed, result, waited)`: `waited` is what `edit_locked` and the cycle check read
# for a suggestion, None for a notice.

def _add_wait(facts, entry, graph, files):
    campaigns = facts["campaigns"]
    cid = entry["id"]
    diff, _added, named = files[cid]
    waits = _reach(graph, cid)
    for other_id in files:
        other = campaigns[other_id]
        if (other_id == cid or other.get("project") != entry.get("project")
                or other_id in waits or cid in _reach(graph, other_id)):
            continue
        other_diff, other_added, other_named = files[other_id]
        ref = _wait_ref(other, entry)
        parked = other.get("state") == PARKED
        needed = sorted(named & other_added)
        if needed:
            yield True, _result(
                "add_wait", entry, ref, needed,
                f"{cid} names {_listed(needed)}, which {other_id} adds"
                + (" (parked)" if parked else ""),
                ref=ref, never_automatic=parked), other
            continue
        shared = sorted((diff | named) & (other_diff | other_named))
        if not shared or (other.get("state") == QUEUED
                          and tuple(other["order"]) > tuple(entry["order"])):
            continue
        if parked:
            yield False, _result(
                "add_wait", entry, ref, shared,
                f"{cid} and {other_id} (parked) change the same files: {_listed(shared)}"), None
        else:
            yield False, _result(
                "add_wait", entry, ref, shared,
                f"{cid} and {other_id} change the same files: {_listed(shared)}", ref=ref), other


def _incomplete_prereq(facts, entry, graph):
    campaigns = facts["campaigns"]
    cid = entry["id"]
    waits = set()
    for node in _reach(graph, cid):
        waits |= names(campaigns[node]) if node in campaigns else {node.removeprefix("ref:")}
    waits |= {r.upper() for r in refs(entry)}
    text = _squash(matchable(entry.get("text")))
    for prereq_id in sorted(graph[cid] & set(campaigns)):
        unnamed = []
        for part in campaigns[prereq_id].get("remainders") or ():
            ref, spec, title = part.get("ref"), part.get("spec_id"), part["title"]
            theirs = {str(i).upper() for i in (ref, spec, part.get("campaign")) if i}
            if part.get("built") or theirs & (names(entry) | waits):
                continue
            if not (_mentions(text, ref, r"[\w-]") or _mentions(text, title)):
                unnamed.append(part)
            elif ref:
                reason = f'{cid} waits on {prereq_id} and names its unbuilt part {ref} "{title}"'
                if not part.get("campaign"):
                    reason += f"; {ref} has no campaign, so the wait blocks until it is queued"
                waited = campaigns.get(resolve(campaigns, ref, entry.get("project"), cid)) or {
                    "idea": {"id": ref}, "spec_id": spec}
                yield True, _result("incomplete_prereq", entry, ref, [title, ref], reason,
                                    ref=ref), waited
            else:
                yield True, _result(
                    "incomplete_prereq", entry, prereq_id, [title],
                    f'{cid} waits on {prereq_id} and names a needed part that is not filed: '
                    f'"{title}"'), None
        if unnamed:
            listed = sorted([p["title"], p.get("ref") or ""] for p in unnamed)
            yield False, _result(
                "incomplete_prereq", entry, prereq_id, listed,
                f"{cid} waits on {prereq_id}, which has unbuilt parts it does not name: "
                + ", ".join(f'"{title}"' for title, _ref in listed)), None


def compute(facts: dict) -> dict:
    """`{"suggestions": [...], "notices": [...]}`. Suggestions are kept needed waits first, then in
    slot order of the target; one that would close a cycle with `after`, `depends_on` and those
    already kept is left out, and so is a wait a person removed."""
    campaigns = facts["campaigns"]
    graph = _graph(campaigns)
    files = _files(facts)
    targets = sorted((e for e in campaigns.values()
                      if e.get("state") == QUEUED and e.get("kind") not in NO_WAIT_KINDS
                      and (facts.get("modes") or {}).get(e.get("project"), "suggest") == "suggest"),
                     key=lambda e: tuple(e["order"]))
    found = []
    for entry in targets:
        found += _add_wait(facts, entry, graph, files)
        found += _incomplete_prereq(facts, entry, graph)
    found.sort(key=lambda row: (not row[0], tuple(campaigns[row[1]["target"]]["order"]),
                                row[1]["other"]))
    kept = {cid: set(nodes) for cid, nodes in graph.items()}
    added: set = set()
    suggestions, notices = [], {}
    for _needed, result, waited in found:
        if waited is None:
            notices.setdefault(result["id"], result)
            continue
        entry = campaigns[result["target"]]
        node = waited.get("id") or f"ref:{result['other'].upper()}"
        if ((entry["id"], node) in added or entry["id"] == node
                or entry["id"] in _reach(kept, node)
                or _removed(entry, waited)):
            continue
        added.add((entry["id"], node))
        kept[entry["id"]].add(node)
        suggestions.append(result)
    return {"suggestions": suggestions, "notices": list(notices.values())}
