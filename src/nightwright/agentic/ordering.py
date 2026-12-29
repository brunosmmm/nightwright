"""SPEC-0741: queue order suggestions from known facts. Pure: the facts of `ordering_facts` in,
suggestions and notices out, and what the order scout is asked (SPEC-0757). No file, git, config or clock access; the schedule the estimates and
`chain_first` read (SPEC-0749) is passed in.

Facts: `{"campaigns": {id: entry}, "modes": {project: "suggest"|"auto"|"off"}, "generated": {project:
[path]}, "dismissed": [result id]}`; a dismissed result is left out (SPEC-0751). An entry
holds `id`,
`state`, `kind`, `project`, `order` (the queue's admission key), `priority`, `created_at`, `spec_id`, `idea` (`{"id"}`),
`after`, `after_removed`, `depends_on`, `diff`, `added`, `named`, `text`, `remainders` (`{title,
ref, spec_id, campaign, built}`) and `aliases` (the other idea ids whose `:SPEC:` names its spec).

For the footprints and `drop_wait` (SPEC-0759) a live entry also holds `resume_to` (the state a
`WAITING` or `PARKED` one goes back to), `scout_files` (the order scout's files, None without)
`waits` (`{after ref: [the refs of the work it still waits for]}`), `dep_waits` (the unmet
`depends_on` ids) and `spec_parts` (`{ref, built}` of the `spec` split lines), and the facts hold
`needs` (`{waiting: {waited on: "yes"|"no"|"unsure"}}`).

For the priority rules a live entry also holds `duration` (seconds, None unknown), `slot_item`,
`slot` (`queue.slot_key` without the priority), `priority_locked`, `place_locked` (moved in the
queue by hand) and `for_human`, and the facts
hold `free_slots`. For SPEC-0886 they hold `history` (`{project: ordering_history.summarize}`),
`released` (the pairs ordering let go as cheap) and `lapsed` (`{"x y": time}` of the waits it
removed as held or cheap). `schedule(priorities, waits)` gives `{campaign: seconds until it ends}` with
those priorities and added waits (a third argument `{campaign: ids}` drops waits first),
without the campaigns that never end; None when unknown."""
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
HUB_OVER = 3                    # a hub file is in the diff, named or scout of more campaigns
#: states after the build: the diff is the whole footprint (SPEC-0759)
BUILT = ("GATING", "TRIAGING", "REVIEWING", "DIVERGENCE_TRIAGE", "CLOSING", "HANDED_OFF")
FILES_SHOWN = 5
#: SPEC-0886: what makes a shared file cheap; a cautious start, to be tuned from `order stats`
CHEAP_SAMPLES = 10
CHEAP_RATE = 0.2
#: the modes that compute suggestions; `auto` also applies them (SPEC-0809)
SUGGESTING = ("suggest", "auto")
#: who the automatic mode writes as
AUTO_BY = "ordering"
_SPEC_LIKE_RE = re.compile(r"^(?!IDEA-)[A-Z][A-Z0-9]*-\d+$")


def suggesting(mode) -> bool:
    return mode in SUGGESTING


def own_wait(entry: dict) -> bool:
    """Whether the `after` entry is one the automatic mode wrote and nobody locked."""
    return entry.get("by") == AUTO_BY and not PV.locked(entry)


SAME_FILES = "change the same files: "


def files_wait(entry: dict) -> bool:
    """SPEC-0897: whether the `after` entry is an own wait added for shared files alone. It ends
    when that work merges and takes in none of its split-off parts."""
    return own_wait(entry) and SAME_FILES in (entry.get("why") or "")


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
                                    e.get("state") != MERGED, e.get("created_at") or "",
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


# ---- the wait graph (SPEC-0759) ---------------------------------------------------------------

def _nodes(campaigns: dict, entry: dict, waited_refs) -> set:
    """The nodes `waited_refs` mean for `entry`, never `entry` itself."""
    out = set()
    for ref in waited_refs:
        found = resolve(campaigns, ref, entry.get("project"), entry["id"])
        if found:
            out.add(found)
        elif str(ref).upper() not in names(entry):
            out.add(f"ref:{str(ref).upper()}")
    return out


def _is_merged(campaigns: dict, node: str) -> bool:
    return (campaigns.get(node) or {}).get("state") == MERGED


def _after_nodes(campaigns: dict, entry: dict) -> dict:
    """`{after ref: the nodes it still waits for}`. Facts without `waits` wait for the ref
    itself while its campaign is not merged."""
    if entry.get("kind") in NO_WAIT_KINDS:
        return {}
    waits, out = entry.get("waits"), {}
    for after in entry.get("after") or []:
        ref = after["ref"]
        if waits is not None:
            out[ref] = _nodes(campaigns, entry, waits.get(ref) or ())
        else:
            out[ref] = {n for n in _nodes(campaigns, entry, [ref])
                        if not _is_merged(campaigns, n)}
    return out


def _unmet_deps(entry: dict) -> list:
    """The `depends_on` ids still waited for; facts without `dep_waits` wait for all of them."""
    unmet = entry.get("dep_waits")
    return list((entry.get("depends_on") if unmet is None else unmet) or ())


def _dep_nodes(campaigns: dict, entry: dict) -> set:
    return {n for n in _nodes(campaigns, entry, _unmet_deps(entry))
            if not _is_merged(campaigns, n)}


def wait_graph(campaigns: dict) -> dict:
    """`{id: the nodes it still waits for directly}`: campaigns, and `ref:<id>` for work no
    campaign stands for. A merged campaign and a met wait give no edge."""
    return {cid: set() if e.get("state") in GONE else
            _dep_nodes(campaigns, e).union(*_after_nodes(campaigns, e).values())
            for cid, e in campaigns.items()}


def wanted(facts: dict) -> dict:
    """What the order scout answers (SPEC-0757): `{"campaigns": [id], "pairs": [(waiting, waited
    on)]}`, the live campaigns of the `suggest` and `auto` projects and every pair of one such project where
    the first waits for the second, directly or indirectly, both in slot order."""
    campaigns = facts.get("campaigns") or {}
    modes = facts.get("modes") or {}
    ids = sorted((cid for cid, e in campaigns.items()
                  if e.get("state") not in GONE and suggesting(modes.get(e.get("project")))),
                 key=lambda cid: (tuple(campaigns[cid].get("order") or ()), cid))
    graph = wait_graph(campaigns)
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
    """`{id: (diff, added, named, scout)}` of the live campaigns, without specs, ledger,
    generated and hub files."""
    generated = facts.get("generated") or {}
    live = {cid: e for cid, e in facts["campaigns"].items() if e.get("state") != MERGED}
    out = {cid: tuple({p for p in e.get(key) or ()
                       if not _excluded(p, generated.get(e.get("project")) or ())}
                      for key in ("diff", "added", "named", "scout_files"))
           for cid, e in live.items()}
    uses: dict = {}
    for cid, (diff, _added, named, scout) in out.items():
        for path in diff | named | scout:
            key = (live[cid].get("project"), path)
            uses[key] = uses.get(key, 0) + 1
    hubs = {key for key, n in uses.items() if n > HUB_OVER}
    return {cid: tuple({p for p in part if (live[cid].get("project"), p) not in hubs}
                       for part in parts)
            for cid, parts in out.items()}


def footprint(entry: dict, files: tuple) -> tuple[set, bool]:
    """`(files, known)` of one campaign from its `_files` parts (SPEC-0759): before the build is
    finished, everything that is known or estimated, and known only with a spec or scout file;
    after it, the diff."""
    diff, _added, named, scout = files
    state = entry.get("state")
    if state in ("WAITING", PARKED):
        state = entry.get("resume_to")
    if state in BUILT:
        return diff, bool(diff)
    return diff | named | scout, bool(named | scout)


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


# ---- removed waits (SPEC-0837) ----------------------------------------------------------------

def _pair_files(files: dict, prints: dict, x: str, y: str) -> set:
    """What `x` and `y` have in common: the footprints' intersection and the files one names that
    the other adds. Empty when either is no live campaign."""
    if x not in prints or y not in prints:
        return set()
    return ((prints[x][0] & prints[y][0])
            | (files[x][2] & files[y][1]) | (files[y][2] & files[x][1]))


def removals_between(entry: dict, waited: dict) -> list[tuple[str, dict]]:
    """`[(key, record)]` of the removals of a wait between the two, either way round, that bind
    until they share more: not by ordering, and not locked (`_removed` reads those)."""
    out = []
    for holder, other in ((entry, waited), (waited, entry)):
        theirs = names(other)
        for rec in holder.get("after_removed") or ():
            if (isinstance(rec, dict) and str(rec.get("ref") or "").upper() in theirs
                    and rec.get("by") != AUTO_BY and not PV.locked(rec)):
                out.append((f"{holder['id']} {rec['ref']} {rec.get('at')}", rec))
    return out


def baselines(facts: dict, seen: dict) -> dict:
    """`{removal key: pair files}` of every such removal record the campaigns hold: what `seen`
    has, else the pair files now."""
    campaigns = facts["campaigns"]
    files = _files(facts)
    prints = {cid: footprint(campaigns[cid], parts) for cid, parts in files.items()}
    out = {}
    for cid, entry in campaigns.items():
        for rec in entry.get("after_removed") or ():
            if (not isinstance(rec, dict) or not rec.get("ref")
                    or rec.get("by") == AUTO_BY or PV.locked(rec)):
                continue
            key = f"{cid} {rec['ref']} {rec.get('at')}"
            if key in seen:
                out[key] = seen[key]
                continue
            other = resolve(campaigns, rec["ref"], entry.get("project"), cid)
            out[key] = sorted(_pair_files(files, prints, cid, other))
    return out


def _covered(facts, files, prints, entry: dict, waited: dict) -> tuple[bool, list | None]:
    """`(covered, mark)` of a wait of `entry` on `waited`: covered when a removal baseline holds
    every pair file they have now; `mark` tells an uncovered result from the one made before the
    removal, None without a baseline."""
    known = facts.get("removed") or {}
    hits = [(rec.get("at"), set(known[key]))
            for key, rec in removals_between(entry, waited) if key in known]
    if not hits:
        return False, None
    now = _pair_files(files, prints, entry["id"], waited.get("id"))
    return (any(now <= base for _at, base in hits),
            [sorted(str(at) for at, _base in hits), sorted(now)])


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


# ---- held items and cheap files (SPEC-0886) -----------------------------------------------------

def _reason(facts: dict, files: dict, x: str, y: str) -> bool:
    """Whether some rule other than shared files makes `x` wait for `y`: `x` names a file `y`
    adds, the order scout said `yes`, `y` is in `x`'s `depends_on`, or `x`'s text asks for it."""
    campaigns = facts["campaigns"]
    if x not in files or y not in files:
        return False
    return bool(files[x][2] & files[y][1]
                or ((facts.get("needs") or {}).get(x) or {}).get(y) == "yes"
                or y in _nodes(campaigns, campaigns[x], campaigns[x].get("depends_on") or ())
                or _names_part(campaigns, campaigns[x], campaigns[y]))


def _shared_only(facts: dict, files: dict, prints: dict, x: str, y: str) -> bool:
    return (x in prints and y in prints and bool(prints[x][0] & prints[y][0])
            and not _reason(facts, files, x, y))


def _held(campaigns: dict, waits: dict, node: str) -> bool:
    """Whether `node` cannot start now; `waits` is the graph of the waits in force and kept."""
    entry = campaigns.get(node) or {}
    state = entry.get("state")
    if state == QUEUED:
        return bool(waits.get(node))
    if state == "WAITING":
        return not entry.get("slot_item") and entry.get("resume_to") != "GATING"
    return state == PARKED


def _open_slot(facts: dict, cid: str) -> bool:
    free = facts.get("free_slots")
    if free is None:
        return False
    takers = {c for c, e in facts["campaigns"].items() if e.get("slot_item")}
    return free >= len(takers | {cid})


def file_rates(facts: dict, project, paths) -> list[tuple[str, dict]] | None:
    """`[(path, history row)]` when every path has enough samples, else None."""
    known = (((facts.get("history") or {}).get(project) or {}).get("files") or {})
    rows = [(path, known.get(path)) for path in sorted(paths)]
    if any(row is None or row["samples"] < CHEAP_SAMPLES for _path, row in rows):
        return None
    return rows


def _cheap(facts: dict, prints: dict, x: str, y: str) -> list | None:
    """The history rows of what `x` and `y` share when waiting costs more than repairing."""
    if x not in prints or y not in prints:
        return None
    project = facts["campaigns"][x].get("project")
    typical = ((facts.get("history") or {}).get(project) or {}).get("typical_s")
    rows = file_rates(facts, project, prints[x][0] & prints[y][0])
    if not rows or typical is None:
        return None
    cost = 0.0
    for _path, row in rows:
        rate = row["conflicts"] / row["samples"]
        if rate > CHEAP_RATE:
            return None
        cost += rate * row["repair_s"]
    return rows if cost < typical else None


def _released(facts: dict, x: str, y: str) -> bool:
    pairs = {tuple(p) for p in facts.get("released") or ()}
    return (x, y) in pairs or (y, x) in pairs


def _lets_run(facts: dict, prints: dict, x: str, y: str) -> bool:
    """Whether the shared files of `x` and `y` are no reason for `x` to wait."""
    return bool(_cheap(facts, prints, x, y)) and (_open_slot(facts, x) or _released(facts, x, y))


def _cheap_notice(facts, prints, entry: dict, other: str, ref: str) -> dict:
    rows = _cheap(facts, prints, entry["id"], other)
    paths = [path for path, _row in rows]
    result = _result(
        "add_wait", entry, ref, ["cheap", paths],
        f"{entry['id']} and {other} run together: "
        + _listed(f"{path} conflicted {row['conflicts']} of {row['samples']} times"
                  for path, row in rows))
    result["cheap"], result["files"] = [entry["id"], other], paths
    return result


# ---- the rules --------------------------------------------------------------------------------
# Each yields `(needed, result, waited)`: `waited` is what `edit_locked` and the cycle check read
# for a suggestion, None for a notice.

def _add_wait(facts, entry, graph, files, prints):
    campaigns = facts["campaigns"]
    cid = entry["id"]
    named = files[cid][2]
    waits = _reach(graph, cid)
    for other_id in files:
        other = campaigns[other_id]
        if (other_id == cid or other.get("project") != entry.get("project")
                or other_id in waits or cid in _reach(graph, other_id)):
            continue
        other_added = files[other_id][1]
        ref = _wait_ref(other, entry)
        if ref in (other.get("follow_ups") or ()):        # SPEC-0818
            continue
        parked = other.get("state") == PARKED
        needed = sorted(named & other_added)
        if needed:
            yield True, _result(
                "add_wait", entry, ref, needed,
                f"{cid} names {_listed(needed)}, which {other_id} adds"
                + (" (parked)" if parked else ""),
                ref=ref, never_automatic=parked), other
            continue
        shared = sorted(prints[cid][0] & prints[other_id][0])
        if not shared or (other.get("state") == QUEUED
                          and tuple(other["order"]) > tuple(entry["order"])):
            continue
        if parked:
            yield False, _result(
                "add_wait", entry, ref, shared,
                f"{cid} and {other_id} (parked) {SAME_FILES}{_listed(shared)}"), None
        else:
            yield False, _result(
                "add_wait", entry, ref, shared,
                f"{cid} and {other_id} {SAME_FILES}{_listed(shared)}", ref=ref), other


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
                if ref in (waited.get("follow_ups") or ()):     # SPEC-0818
                    continue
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


# ---- removal of waits (SPEC-0759) -------------------------------------------------------------

def _names_part(campaigns: dict, entry: dict, other: dict) -> bool:
    """Whether `entry`'s text names `other`'s idea or a split remainder `other` builds, as
    `_incomplete_prereq` matches them: it would ask for the wait again."""
    theirs, ids, titles = names(other), {_idea(other), *(other.get("aliases") or ())}, set()
    for owner in campaigns.values():
        for part in owner.get("remainders") or ():
            if theirs & {str(i).upper() for i in
                         (part.get("ref"), part.get("spec_id"), part.get("campaign")) if i}:
                ids.add(part.get("ref"))
                titles.add(part["title"])
    text = _squash(matchable(entry.get("text")))
    return (any(_mentions(text, i, r"[\w-]") for i in ids if i)
            or any(_mentions(text, title) for title in titles))


def _free(facts: dict, prints: dict, x: str, y: str) -> bool:
    """Whether `x` can be built without waiting for `y`: both live in one project, their
    footprints known and apart, no need between them and no text that asks for it."""
    campaigns = facts["campaigns"]
    if x not in prints or y not in prints:          # `prints` holds the live campaigns
        return False
    (files, known), (others, other_known) = prints[x], prints[y]
    return (campaigns[x].get("project") == campaigns[y].get("project")
            and known and other_known and not files & others
            and ((facts.get("needs") or {}).get(x) or {}).get(y) == "no"
            and not _names_part(campaigns, campaigns[x], campaigns[y]))


def _lost(before: dict, after: dict, live) -> set:
    """Every `(x, y)` where `x` waits for `y`, directly or indirectly, in `before` only."""
    return {(x, y) for x in live for y in _reach(before, x) - _reach(after, x) if x != y}


def _unfiled_joins(campaigns: dict, graph: dict, target: dict, after: dict, dropped: str,
                   lost: set) -> bool:
    """Whether a lost pair went through an idea wait to an unmerged campaign with an unfiled
    split remainder: that part has no footprint and would join the wait once filed."""
    nodes = after[dropped]

    def idea_nodes(waits_of, waits, only=None):
        return set().union(*(
            waits.get(a["ref"], set()) for a in waits_of.get("after") or []
            if only in (None, a["ref"]) and (a.get("kind") or (
                "idea" if a["ref"].upper().startswith("IDEA-") else "spec")) == "idea"))

    behind = set(nodes).union(*(_reach(graph, n) for n in nodes))
    start = idea_nodes(target, after, only=dropped)
    for node in behind:
        if node in campaigns:
            start |= idea_nodes(campaigns[node], _after_nodes(campaigns, campaigns[node]))
    through = start.union(*(_reach(graph, n) for n in start))
    return any(y in through and campaigns.get(y, {}).get("state") not in (None, *GONE)
               and any(not p.get("ref") for p in campaigns[y].get("remainders") or ())
               for _x, y in lost)


def _apart(facts: dict, files: dict, prints: dict, x: str, y: str) -> bool:
    """SPEC-0837: whether nothing speaks for `x` waiting for `y`. Unlike `_free`, the order scout
    need not have said `no`."""
    campaigns = facts["campaigns"]
    if x not in prints or y not in prints:
        return False
    (mine, known), (others, other_known) = prints[x], prints[y]
    return (known and other_known and not mine & others
            and not files[x][2] & files[y][1]
            and ((facts.get("needs") or {}).get(x) or {}).get(y) != "yes"
            and not _names_part(campaigns, campaigns[x], campaigns[y]))


def _drop_result(campaigns, entry, after, deps, ref, adds, deciding, lead) -> dict:
    """The `drop_wait` result of removing `ref` and adding `adds`; `lead` says why."""
    cid = entry["id"]
    stays = [r for r, found in after.items() if r != ref and found]
    stays += [d for d in _unmet_deps(entry) if _nodes(campaigns, entry, [d]) & deps]
    stays = list(dict.fromkeys(str(s) for s in stays + adds))
    result = _result(
        "drop_wait", entry, ref, deciding,
        f"remove the wait of {cid} after {ref}: {lead}; "
        + (f"{cid} keeps waiting for {_listed(stays)}" if stays else f"{cid} then waits for nothing"))
    result["edit"] = {"drop_wait": {"campaign": cid, "ref": ref, "add": adds}}
    return result


def _lapsed(facts, entry, graph, files, prints, after, wait: dict):
    """SPEC-0837: `(result, dropped nodes, [])` of removing ordering's own wait `wait` once
    nothing justifies it, or None."""
    campaigns = facts["campaigns"]
    cid, ref = entry["id"], wait["ref"]
    nodes = after.get(ref) or set()
    if not nodes or nodes & _nodes(campaigns, entry, entry.get("depends_on") or ()):
        return None
    deps = _dep_nodes(campaigns, entry)
    others = deps.union(*(found for r, found in after.items() if r != ref))
    live = [c for c, e in campaigns.items() if e.get("state") not in GONE]
    lost = _lost(graph, {**graph, cid: others}, live)
    pairs = {(cid, node) for node in nodes} | lost
    if (not all(_apart(facts, files, prints, x, y) for x, y in pairs)
            or _unfiled_joins(campaigns, graph, entry, after, ref, lost)):
        return None
    result = _drop_result(campaigns, entry, after, deps, ref, [], wait.get("at"),
                          "ordering added it, and they no longer share a file or need each other")
    result["locked"], result["own_lapsed"] = False, True
    return result, nodes - others, []


def _yielded(facts, entry, graph, files, prints, after, wait: dict):
    """SPEC-0886: `(result, dropped nodes, added ids)` of removing ordering's own wait `wait`
    on work it only shares files with, which is held, or cheap while a slot is open; or None."""
    campaigns = facts["campaigns"]
    cid, ref = entry["id"], wait["ref"]
    nodes = after.get(ref) or set()
    if not nodes or nodes & _nodes(campaigns, entry, entry.get("depends_on") or ()):
        return None
    cheap = []
    for node in sorted(nodes):
        if not _shared_only(facts, files, prints, cid, node):
            return None
        if _held(campaigns, graph, node):
            continue
        if not (_open_slot(facts, cid) and _cheap(facts, prints, cid, node)):
            return None
        cheap.append([cid, node])
    deps = _dep_nodes(campaigns, entry)
    others = deps.union(*(found for r, found in after.items() if r != ref))
    released = _reach(graph, cid) - _reach({**graph, cid: others}, cid) - nodes - {cid}
    adds: set = set()
    for node in sorted(released & set(files)):
        needed = _reason(facts, files, cid, node)
        if not needed and (not prints[cid][0] & prints[node][0]
                           or _held(campaigns, graph, node)
                           or _lets_run(facts, prints, cid, node)):
            continue
        if (cid in _reach(graph, node)
                or node in (campaigns[node].get("follow_ups") or ())
                or _removed(entry, campaigns[node])
                or _covered(facts, files, prints, entry, campaigns[node])[0]):
            if needed:
                return None
            continue
        adds.add(node)
    cut = {**graph, cid: others | adds}
    live = [c for c, e in campaigns.items() if e.get("state") not in GONE]
    if any(x != cid and _reason(facts, files, x, y) for x, y in _lost(graph, cut, live)):
        return None
    kept = sorted(adds)
    for y in list(kept):
        if any(other != y and y in _reach(cut, other) for other in kept):
            kept.remove(y)
    why = "cheap" if cheap else "held"
    result = _drop_result(
        campaigns, entry, after, deps, ref, kept, [wait.get("at"), kept],
        "they only share files, and "
        + ("past conflicts there were rare and cheap" if cheap else "it cannot start yet"))
    result.update(locked=False, own_lapsed=True, why=why, cheap=cheap,
                  pairs=[[cid, node] for node in sorted(nodes)])
    return result, nodes - others, kept


def _drop_wait(facts, entry, graph, files, prints, after, wait: dict):
    """`(result, dropped nodes, added ids)` of removing the `after` entry `wait`, or None."""
    campaigns = facts["campaigns"]
    cid, ref = entry["id"], wait["ref"]
    nodes = after.get(ref) or set()
    deps = _dep_nodes(campaigns, entry)
    # what `depends_on` names, met or not, is the spec's own statement
    if not nodes or nodes & _nodes(campaigns, entry, entry.get("depends_on") or ()):
        return None
    others = deps.union(*(found for r, found in after.items() if r != ref))
    live = [c for c, e in campaigns.items() if e.get("state") not in GONE]
    lost = _lost(graph, {**graph, cid: others}, live)
    if _unfiled_joins(campaigns, graph, entry, after, ref, lost):
        return None
    adds: set = set()
    cut = {**graph, cid: others}

    def barred(y) -> bool:
        """SPEC-0886: `cid` gets no wait for shared files alone on held work, nor on a pair let
        go as cheap."""
        return (y not in nodes and _shared_only(facts, files, prints, cid, y)
                and (_held(campaigns, graph, y)
                     or bool(_released(facts, cid, y) and _cheap(facts, prints, cid, y))))

    while True:
        unfree = [(x, y) for x, y in lost if not _free(facts, prints, x, y)]
        # whoever needs such work for another reason keeps it through the old wait
        if any(barred(y) and _reason(facts, files, x, y) for x, y in unfree):
            return None
        needed = {y for _x, y in unfree if not barred(y)}
        if not needed:
            break
        if needed <= adds or any(
                y == cid or y in nodes or y not in prints or cid in _reach(graph, y)
                or y in (campaigns[y].get("follow_ups") or ())      # SPEC-0818
                or _removed(entry, campaigns[y])
                or _covered(facts, files, prints, entry, campaigns[y])[0]      # SPEC-0837
                for y in needed):
            return None
        adds |= needed
        cut = {**graph, cid: others | adds}
        lost = _lost(graph, cut, live)
    if not lost:
        return None
    kept = sorted(adds)
    for y in list(kept):
        if any(other != y and y in _reach(cut, other) for other in kept):
            kept.remove(y)
    result = _drop_result(campaigns, entry, after, deps, ref, kept, kept,
                          "nothing it releases shares a file or is needed")
    result["locked"] = PV.locked(wait)
    return result, nodes - others, kept


def _removals(facts, targets, files, prints) -> list:
    """The `drop_wait` results of the targets' `after` entries, in their order."""
    campaigns, graph, found = facts["campaigns"], wait_graph(facts["campaigns"]), []
    for entry in targets:
        after = _after_nodes(campaigns, entry)
        for wait in entry.get("after") or []:
            got = own_wait(wait) and _lapsed(facts, entry, graph, files, prints, after, wait)
            got = got or (own_wait(wait)
                          and _yielded(facts, entry, graph, files, prints, after, wait))
            got = got or _drop_wait(facts, entry, graph, files, prints, after, wait)
            if got:
                found.append(got)
    return found


def with_edit(facts: dict, edit: dict, record: dict) -> dict:
    """`facts` as they would be after the wait edit `edit` made with the provenance `record`, for
    a dry run; `facts` is not changed."""
    ((kind, args),) = edit.items()
    cid = args["campaign"]
    campaigns = dict(facts["campaigns"])
    entry = campaigns[cid]
    after = list(entry.get("after") or [])
    removed = list(entry.get("after_removed") or [])
    waits = None if entry.get("waits") is None else dict(entry["waits"])
    if kind == "drop_wait":
        after = [a for a in after if a["ref"] != args["ref"]]
        (waits or {}).pop(args["ref"], None)
        removed.append({"ref": args["ref"], **record})
        added = [(c, "campaign") for c in args["add"]]
    else:
        ref = args["ref"]
        added = [(ref, "campaign" if ref in campaigns else
                  "idea" if ref.upper().startswith("IDEA-") else "spec")]
    for ref, ref_kind in added:
        removed = [r for r in removed if r.get("ref") != ref]
        if all(a["ref"] != ref for a in after):
            after.append({"ref": ref, "kind": ref_kind, **record})
        if waits is not None:
            waits[ref] = _would_wait(campaigns, entry, ref, ref_kind)
    campaigns[cid] = {**entry, "after": after, "after_removed": removed, "waits": waits}
    return {**facts, "campaigns": campaigns}


def _would_wait(campaigns: dict, entry: dict, ref: str, kind: str) -> list:
    """The `waits` refs of a new `after` entry, from what the facts hold."""
    found = resolve(campaigns, ref, entry.get("project"), entry["id"])
    if found and _is_merged(campaigns, found):
        return []
    parts, todo = [], [found] if kind == "idea" else []
    while todo:
        holder = campaigns.get(todo.pop()) or {}
        for part in [*(holder.get("remainders") or ()), *(holder.get("spec_parts") or ())]:
            part_ref = part.get("ref")
            if part_ref and not part.get("built") and part_ref not in (ref, *parts):
                parts.append(part_ref)
                todo.append(resolve(campaigns, part_ref, entry.get("project"), entry["id"]))
    if names(entry) & {p.upper() for p in parts}:
        parts = []
    graph = wait_graph(campaigns)
    return [ref] + [p for p in parts if entry["id"] not in
                    _reach(graph, resolve(campaigns, p, entry.get("project"), entry["id"]))]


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
    slot = tuple(entry.get("slot") or (1, *order[1:]))
    if priority is None:
        return (order[0], *slot)
    if slot[1] == 0:                    # SPEC-0802: a placed one
        if entry.get("place_locked"):   # a priority change leaves it where it stands
            return (order[0], *slot)
        slot = (slot[0], 1, 0, *slot[3:])
    return (priority, *slot)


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


def _ends(schedule, chain: set, priorities=None, waits=None, removed=None):
    """`(now, with the edit)`: seconds until the last campaign of `chain` ends; None when there
    is no schedule or one of them never ends."""
    if schedule is None:
        return None
    edit = (priorities or {}, waits or {}, *([removed] if removed else []))
    runs = (schedule({}, {}), schedule(*edit))
    if any(run is None or not chain <= set(run) for run in runs):
        return None
    return tuple(max(run[c] for c in chain) for run in runs)


def _estimate(ends):
    return None if ends is None else {"before_s": round(ends[0]), "after_s": round(ends[1])}


def _prioritize(rule, campaigns, entry, other, priority, deciding, reason) -> dict:
    result = _result(rule, entry, other, [priority, sorted(deciding)], reason)
    result["edit"] = {"prioritize": {"campaign": entry["id"], "priority": priority}}
    result["locked"] = any(e.get("priority_locked") or e.get("place_locked")
                           for e in [entry, *_passed(campaigns, entry, priority)])
    return result


def _inherit_priority(campaigns, chains, entry):
    cid = entry["id"]
    better = sorted((e for e in (campaigns[c] for c in chains[cid] - {cid})
                     if e.get("priority_locked") and e["priority"] in (1, 2)
                     and e["priority"] < entry["priority"]), key=_slot_key)
    if not better:
        return None
    priority = min(e["priority"] for e in better)
    better.sort(key=lambda e: e["priority"] != priority)
    carry = [e["id"] for e in better if e["priority"] == priority]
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
    for priority in range(entry["priority"] - 1, 0, -1):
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

    for priority in range(entry["priority"] - 1, 0, -1):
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
    """`{"suggestions": [...], "notices": [...]}`. A wait for shared files only is not suggested
    on held work, and is a notice where the pair is let run as cheap (SPEC-0886). Wait suggestions come first, needed waits
    before shared files, then in slot order of the target; one that would close a cycle with
    `after`, `depends_on` and those already kept is left out, and so is a wait a person removed,
    or one others removed while the two share no new file (SPEC-0837).
    The removals (SPEC-0759) and then the priority suggestions follow, in slot order of the
    target. Each suggestion has `estimate`
    (None when unknown) and `locked`."""
    campaigns = facts["campaigns"]
    graph = _graph(campaigns)
    files = _files(facts)
    chains = _chains(campaigns, graph)
    prints = {cid: footprint(campaigns[cid], parts) for cid, parts in files.items()}
    targets = sorted((e for e in campaigns.values()
                      if e.get("state") == QUEUED
                      and suggesting((facts.get("modes") or {}).get(e.get("project"), "suggest"))),
                     key=lambda e: tuple(e["order"]))
    found = []
    for entry in (e for e in targets if e.get("kind") not in NO_WAIT_KINDS):
        found += _add_wait(facts, entry, graph, files, prints)
        found += _incomplete_prereq(facts, entry, graph)
    found.sort(key=lambda row: (not row[0], tuple(campaigns[row[1]["target"]]["order"]),
                                row[1]["other"]))
    kept = {cid: set(nodes) for cid, nodes in graph.items()}
    holding = wait_graph(campaigns)
    lapsed = facts.get("lapsed") or {}
    added: set = set()
    suggestions, notices = [], {}
    dismissed = set(facts.get("dismissed") or ())
    for needed, result, waited in found:
        if waited is not None:                                     # SPEC-0837
            covered, mark = _covered(facts, files, prints, campaigns[result["target"]], waited)
            if covered:
                continue
            if mark:                        # a new id: an earlier change added the same wait
                result["id"] = result_id(result["rule"], result["project"], result["target"],
                                         result["other"], [result["id"], *mark])
            # SPEC-0886: a new id once ordering removed this wait as held or cheap
            at = lapsed.get(f"{result['target']} {waited.get('id')}")
            if at:
                result["id"] = result_id(result["rule"], result["project"], result["target"],
                                         result["other"], [result["id"], at])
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
        if not needed and _shared_only(facts, files, prints, entry["id"], node):
            if _held(campaigns, holding, node):
                continue
            if _lets_run(facts, prints, entry["id"], node):
                note = _cheap_notice(facts, prints, entry, node, result["other"])
                if note["id"] not in dismissed:
                    notices.setdefault(note["id"], note)
                continue
        added.add((entry["id"], node))
        kept[entry["id"]].add(node)
        holding.setdefault(entry["id"], set()).add(node)
        # the wait on the campaign the ref means; none when that one is merged
        ref = result["edit"]["add_wait"]["ref"]
        other = resolve(campaigns, ref, entry.get("project"), entry["id"])
        ends = None
        if other:
            waits = {} if campaigns[other].get("state") == MERGED else {entry["id"]: [other]}
            ends = _ends(schedule, chains[entry["id"]], waits=waits)
        result["estimate"], result["locked"] = _estimate(ends), False
        suggestions.append(result)
    waiting = [e for e in targets if e.get("kind") not in NO_WAIT_KINDS]
    for result, dropped, added_ids in _removals(facts, waiting, files, prints):
        if result["id"] in dismissed:
            continue
        target = result["target"]
        result["estimate"] = _estimate(_ends(
            schedule, chains[target], waits={target: added_ids}, removed={target: dropped}))
        suggestions.append(result)
    for entry in (e for e in targets if not e.get("place_locked")):      # SPEC-0802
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
