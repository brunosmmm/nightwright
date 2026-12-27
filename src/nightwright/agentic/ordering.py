"""SPEC-0741: queue order suggestions from known facts. Pure: the facts of `ordering_facts` in,
suggestions and notices out, and what the order scout is asked (SPEC-0757). No file, git, config or clock access; the schedule the estimates and
`chain_first` read (SPEC-0749) is passed in.

Facts: `{"campaigns": {id: entry}, "modes": {project: "suggest"|"off"}, "generated": {project:
[path]}, "dismissed": [result id]}`; a dismissed result is left out (SPEC-0751). An entry
holds `id`,
`state`, `kind`, `project`, `order` (the queue's admission key), `spec_id`, `idea` (`{"id"}`),
`after`, `after_removed`, `depends_on`, `diff`, `added`, `named`, `text`, `remainders` (`{title,
ref, spec_id, campaign, built}`) and `aliases` (the other idea ids whose `:SPEC:` names its spec).

For the priority rules a live entry also holds `duration` (seconds, None unknown), `slot_item`,
`slot` (`queue.slot_key` without the priority), `priority_locked` and `for_human`, and the facts
hold `free_slots`. `schedule(priorities, waits)` gives `{campaign: seconds until it ends}` with
those priorities and added waits, without the campaigns that never end; None when unknown."""
from __future__ import annotations

import hashlib
import json
import re

from . import provenance as PV

QUEUED, PARKED, MERGED = "QUEUED", "PARKED", "MERGED"
#: admission does not read `after` for these, so a suggested wait would hold nothing
NO_WAIT_KINDS = ("merge", "fixforward", "revert")
GONE = (MERGED, "ABANDONED")    # not live: in no chain
#: `chain_first` (SPEC-0749): the shortest chain it moves ahead, and the least it must gain
CHAIN_MIN_S = 45 * 60
SAVING_MIN_S = 10 * 60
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


def wanted(facts: dict) -> dict:
    """What the order scout answers (SPEC-0757): `{"campaigns": [id], "pairs": [(waiting, waited
    on)]}`, the live campaigns of the `suggest` projects and every pair of one such project where
    the first waits for the second, directly or indirectly, both in slot order."""
    campaigns = facts.get("campaigns") or {}
    modes = facts.get("modes") or {}
    ids = sorted((cid for cid, e in campaigns.items()
                  if e.get("state") not in GONE and modes.get(e.get("project")) == "suggest"),
                 key=lambda cid: (tuple(campaigns[cid].get("order") or ()), cid))
    graph = _graph(campaigns)
    pairs = []
    for cid in ids:
        waits = _reach(graph, cid)
        pairs += [(cid, other) for other in ids
                  if other != cid and other in waits
                  and campaigns[other].get("project") == campaigns[cid].get("project")]
    return {"campaigns": ids, "pairs": pairs}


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


# ---- the priority rules (SPEC-0749) -----------------------------------------------------------

def _chains(campaigns: dict, graph: dict) -> dict:
    """`{id: the campaign and every live one that waits for it, directly or indirectly}`."""
    out = {cid: {cid} for cid in campaigns}
    for cid, e in campaigns.items():
        if e.get("state") not in GONE:
            for node in _reach(graph, cid):
                if node in out:
                    out[node].add(cid)
    return out


def _slot_key(entry: dict, priority=None) -> tuple:
    order = tuple(entry["order"])
    return (order[0] if priority is None else priority,
            *(entry.get("slot") or (1, *order[1:])))


def _passed(campaigns: dict, target: dict, priority: int) -> list:
    """The slot items that sort before the target now and after it with `priority`, in slot
    order."""
    now, then = _slot_key(target), _slot_key(target, priority)
    return sorted((e for e in campaigns.values()
                   if e.get("slot_item") and then < _slot_key(e) < now), key=_slot_key)


def _total(campaigns: dict, chain: set):
    durations = [campaigns[c].get("duration") for c in chain]
    return None if None in durations else sum(durations)


def _for_human_chain(campaigns: dict, chain: set) -> bool:
    return PV.any_for_human(campaigns[c] for c in chain)


def _unrelated(chains: dict, a: str, b: str) -> bool:
    return b not in chains[a] and a not in chains[b]


def _ends(schedule, chain: set, priorities=None, waits=None):
    """`(now, with the edit)`: seconds until the last campaign of `chain` ends; None when there
    is no schedule or one of them never ends."""
    if schedule is None:
        return None
    runs = (schedule({}, {}), schedule(priorities or {}, waits or {}))
    if any(run is None or not chain <= set(run) for run in runs):
        return None
    return tuple(max(run[c] for c in chain) for run in runs)


def _estimate(ends):
    return None if ends is None else {"before_s": round(ends[0]), "after_s": round(ends[1])}


def _prioritize(rule, campaigns, entry, other, priority, deciding, reason) -> dict:
    result = _result(rule, entry, other, [priority, sorted(deciding)], reason)
    result["edit"] = {"prioritize": {"campaign": entry["id"], "priority": priority}}
    result["locked"] = any(e.get("priority_locked")
                           for e in [entry, *_passed(campaigns, entry, priority)])
    return result


def _inherit_priority(campaigns, chains, entry):
    cid = entry["id"]
    better = sorted((e for e in (campaigns[c] for c in chains[cid] - {cid})
                     if e.get("priority_locked") and e["order"][0] in (1, 2)
                     and e["order"][0] < entry["order"][0]), key=_slot_key)
    if not better:
        return None
    priority = better[0]["order"][0]
    carry = [e["id"] for e in better if e["order"][0] == priority]
    return _prioritize(
        "inherit_priority", campaigns, entry, better[0]["id"], priority, carry,
        f"{_listed(sorted(carry))} waits for {cid} and a person gave it priority {priority}")


def _for_human_first(campaigns, chains, entry):
    """The suggestion, or the notice (`edit` None), or None."""
    cid = entry["id"]
    if not entry.get("slot_item") or not _for_human_chain(campaigns, chains[cid]):
        return None
    ahead = sorted((e for e in campaigns.values()
                    if e.get("slot_item") and _slot_key(e) < _slot_key(entry)
                    and _unrelated(chains, cid, e["id"])
                    and not _for_human_chain(campaigns, chains[e["id"]])), key=_slot_key)
    if not ahead:
        return None
    best, most = None, []
    for priority in range(entry["order"][0] - 1, 0, -1):
        passed = _passed(campaigns, entry, priority)
        if len(passed) > len(most) and not any(
                _for_human_chain(campaigns, chains[e["id"]]) for e in passed):
            best, most = priority, passed
    if best is None:
        return _result("for_human_first", entry, ahead[0]["id"], [],
                       f"a person ordered {cid} or work waiting for it, and {ahead[0]['id']} is "
                       f"ahead of it; no priority can move {cid} ahead")
    ids = [e["id"] for e in most]
    return _prioritize(
        "for_human_first", campaigns, entry, ids[0], best, ids,
        f"a person ordered {cid} or work waiting for it; at priority {best} it goes ahead of "
        f"{_listed(ids)}")


def _chain_first(campaigns, chains, entry, free_slots, schedule):
    cid = entry["id"]
    if not entry.get("slot_item") or schedule is None:
        return None
    if sum(bool(e.get("slot_item")) for e in campaigns.values()) <= free_slots:
        return None
    total = _total(campaigns, chains[cid])
    if total is None or total < CHAIN_MIN_S:
        return None

    def qualifies(other):
        chain = chains[other["id"]]
        theirs = _total(campaigns, chain)
        return (_unrelated(chains, cid, other["id"]) and theirs is not None
                and theirs <= total / 2 and not _for_human_chain(campaigns, chain))

    for priority in range(entry["order"][0] - 1, 0, -1):
        passed = _passed(campaigns, entry, priority)
        if not all(qualifies(e) for e in passed):
            return None                             # a larger raise passes that one too
        if not passed:
            continue
        ends = _ends(schedule, chains[cid], {cid: priority})
        if ends is not None and ends[0] - ends[1] >= SAVING_MIN_S:
            ids = [e["id"] for e in passed]
            return _prioritize(
                "chain_first", campaigns, entry, ids[0], priority, ids,
                f"{cid} and the work waiting for it take {round(total / 60)}m; at priority "
                f"{priority} it goes ahead of the shorter {_listed(ids)}")
    return None


def _priority_rules(facts, chains, entry, schedule, dismissed):
    """The first of `inherit_priority`, `for_human_first` and `chain_first` that has a result
    which is not dismissed."""
    campaigns = facts["campaigns"]
    rules = (lambda: _inherit_priority(campaigns, chains, entry),
             lambda: _for_human_first(campaigns, chains, entry),
             lambda: _chain_first(campaigns, chains, entry, facts.get("free_slots", 0), schedule))
    for rule in rules:
        result = rule()
        if result is not None and result["id"] not in dismissed:
            return result
    return None


def compute(facts: dict, schedule=None) -> dict:
    """`{"suggestions": [...], "notices": [...]}`. Wait suggestions come first, needed waits
    before shared files, then in slot order of the target; one that would close a cycle with
    `after`, `depends_on` and those already kept is left out, and so is a wait a person removed.
    The priority suggestions follow, in slot order of the target. Each suggestion has `estimate`
    (None when unknown) and `locked`."""
    campaigns = facts["campaigns"]
    graph = _graph(campaigns)
    files = _files(facts)
    chains = _chains(campaigns, graph)
    targets = sorted((e for e in campaigns.values()
                      if e.get("state") == QUEUED
                      and (facts.get("modes") or {}).get(e.get("project"), "suggest") == "suggest"),
                     key=lambda e: tuple(e["order"]))
    found = []
    for entry in (e for e in targets if e.get("kind") not in NO_WAIT_KINDS):
        found += _add_wait(facts, entry, graph, files)
        found += _incomplete_prereq(facts, entry, graph)
    found.sort(key=lambda row: (not row[0], tuple(campaigns[row[1]["target"]]["order"]),
                                row[1]["other"]))
    kept = {cid: set(nodes) for cid, nodes in graph.items()}
    added: set = set()
    suggestions, notices = [], {}
    dismissed = set(facts.get("dismissed") or ())
    for _needed, result, waited in found:
        if result["id"] in dismissed:       # before the cycle check: its edge holds nothing
            continue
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
        # the wait on the campaign the ref means; none when that one is merged
        ref = result["edit"]["add_wait"]["ref"]
        other = resolve(campaigns, ref, entry.get("project"), entry["id"])
        ends = None
        if other:
            waits = {} if campaigns[other].get("state") == MERGED else {entry["id"]: [other]}
            ends = _ends(schedule, chains[entry["id"]], waits=waits)
        result["estimate"], result["locked"] = _estimate(ends), False
        suggestions.append(result)
    for entry in targets:
        result = _priority_rules(facts, chains, entry, schedule, dismissed)
        if result is None:
            continue
        if result["edit"] is None:
            notices.setdefault(result["id"], result)
            continue
        priority = result["edit"]["prioritize"]["priority"]
        result["estimate"] = _estimate(
            _ends(schedule, chains[entry["id"]], {entry["id"]: priority}))
        suggestions.append(result)
    return {"suggestions": suggestions, "notices": list(notices.values())}
