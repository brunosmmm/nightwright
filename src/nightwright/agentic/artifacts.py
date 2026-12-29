"""One campaign's per-loop artifact dataflow (`nw.flow.artifacts.v1`, SPEC-0613): what the review
personas passed between them, from `packet-loop-N.json`, `findings-loop-N.json` and the ledger.
Shared by `nw campaign artifacts` and the dashboard drilldown. Writes nothing; not imported by
any queue-side module."""
from __future__ import annotations

import json
import re
import stat
from pathlib import Path

from . import review_set as RS
from . import collator as CO
from . import packet as PK
from . import persona_defs as PD
from . import store
from .followups import finding_key

SCHEMA = "nw.flow.artifacts.v1"
MAX_BYTES = 4 * 1024 * 1024
_NAME_RE = re.compile(r"^(packet|findings)-loop-(\d+)\.json$")
_COLLATION_EVENTS = ("findings_collated", "collator_failed")
_STATUSES = ("done", "failed", "skipped")
_PRIOR = ("open", "fixed", "waived")
# what a document of the right schema but the wrong shape raises while it is summed up
_BAD = (AttributeError, KeyError, TypeError, ValueError)


def _files(cdir: Path) -> dict:
    """`{(kind, loop): path}` of the artifact files the campaign directory names."""
    try:
        names = [p.name for p in cdir.iterdir()]
    except OSError:
        return {}
    out = {}
    for name in names:
        m = _NAME_RE.match(name)
        if m and name == f"{m[1]}-loop-{int(m[2])}.json":
            out[(m[1], int(m[2]))] = cdir / name
    return out


def _load(path: Path, schema: str) -> dict:
    """The document at `path`; ValueError / OSError when it cannot be used."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("not a regular file")
    with open(path, "rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("over the size cap")
    try:
        doc = json.loads(data.decode("utf-8"))
    except RecursionError:
        raise ValueError("nested too deeply") from None
    if not isinstance(doc, dict) or doc.get("schema") != schema:
        raise ValueError("wrong schema")
    return doc


AC_TEXT_MAX = 2_000                  # SPEC-0657
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _text(value) -> str | None:
    """A value shown as it is in the file: a string, else nothing (`NaN` would break the JSON)."""
    return value if isinstance(value, str) else None


def _packet(doc: dict) -> dict:
    ac_map = doc.get("ac_map")
    coverage = None if ac_map is None else {e["ac"]: e["coverage"] for e in ac_map}
    acs = []
    for a in doc["acs"]:
        c = (coverage or {}).get(a["id"])
        text = _text(a.get("text"))
        acs.append({"id": str(a["id"]), "coverage": c if c in PK.COVERAGE else None,
                    "text": None if text is None else _CTRL.sub("", _ANSI.sub("", text))[:AC_TEXT_MAX]})
    counts = {k: None if coverage is None else sum(1 for a in acs if a["coverage"] == k)
              for k in PK.COVERAGE}
    prior = [f.get("status") for f in doc.get("findings") or []]
    return {"mode": _text(doc.get("mode")), "acs": acs, **counts,
            "prior": {k: prior.count(k) for k in _PRIOR}}


def _collation(doc: dict, spec_id, filed: dict) -> tuple:
    """`(collation, {persona: [scope of each of its inputs]})`."""
    if doc.get("status") not in _STATUSES:
        raise ValueError("unknown status")
    inputs, records = doc["inputs"], doc["collated"]
    by_id = {f["id"]: f for f in inputs}
    scopes = CO.scope_map(records)
    out = []
    for r in records:
        if r["scope"] != "out":
            continue
        for i in [r["id"], *(r.get("merged") or [])]:
            f = by_id.get(i)
            if f is None:
                continue
            out.append({"id": str(i), "persona": str(f["persona"]),
                        "title": str(f.get("title") or ""),
                        "tie": _text(r.get("tie")), "reason": _text(r.get("reason")),
                        "idea_id": filed.get(finding_key(spec_id, f.get("title"),
                                                         f.get("files")))})
    personas: dict = {}
    for f in inputs:
        personas.setdefault(str(f["persona"]), []).append(scopes.get(f["id"], (None,))[0])
    return ({"status": doc["status"], "raised": len(inputs),
             "merged": sum(len(r.get("merged") or []) for r in records),
             "in_scope": sum(1 for r in records if r["scope"] == "in"),
             "out_of_scope": sum(1 for r in records if r["scope"] == "out"),
             "out": out}, personas)


def _reviewer_runs(events: list) -> list:
    """Every `run.start` as `(position, persona, run_id, loop)`. Its loop is its own `loop`
    (packet flag on), else that of the first collation event after it; else None."""
    runs, waiting = [], []
    for pos, e in enumerate(events):
        kind = e.get("type")
        if kind == "run.start":
            runs.append([pos, str(e.get("persona")), e.get("run_id"), e.get("loop")])
            if not isinstance(e.get("loop"), int):
                runs[-1][3] = None
                waiting.append(runs[-1])
        elif kind in _COLLATION_EVENTS and isinstance(e.get("loop"), int):
            for run in waiting:
                run[3] = e["loop"]
            waiting = []
    return runs


def _overwritten(events: list, loop: int) -> bool:
    """A repeated collation (done or failed) or a repeated packet build of this loop number. The
    marshal's result is a second `review_packet` event for one build: it carries `ac_map`."""
    mine = [e for e in events if e.get("loop") == loop]
    collations = sum(1 for e in mine if e.get("type") in _COLLATION_EVENTS)
    builds = sum(1 for e in mine if e.get("type") == "review_packet" and e.get("ok") is True
                 and "ac_map" not in e)
    return collations > 1 or builds > 1


def _personas(state: dict, events: list) -> list:
    """The reviewer personas of the campaign's repo, the builtin ones when it cannot be read."""
    root = (state.get("repo") or {}).get("root")
    try:
        if root and Path(root).is_dir():
            found = PD.reviewer_names(root)
            return found + [n for n in RS.names(events) if n not in found]
    except (ValueError, OSError):
        pass
    return list(RS.names(events))


def _reviewers(names, runs, ends, loop, cutoff, inputs) -> list:
    """One row per persona with a selected run in this loop or findings in `inputs` (None without
    a collation)."""
    newest = {}
    for pos, persona, run_id, at in runs:
        if at == loop and (cutoff is None or pos < cutoff):
            newest[persona] = run_id
    given = inputs or {}
    order = list(names) + sorted(p for p in given if p not in names)
    rows = []
    for persona in order:
        if persona not in newest and persona not in given:
            continue
        end = ends.get(newest.get(persona)) or {}
        verdict = end.get("verdict") if end.get("verdict_ok") else None
        verdict = verdict if isinstance(verdict, dict) else {}
        mine = None if inputs is None else given.get(persona, [])
        rows.append({"persona": persona, "run_id": newest.get(persona),
                     "verdict": verdict.get("verdict"), "score": verdict.get("score"),
                     "findings": None if mine is None else len(mine),
                     "in_scope": None if mine is None else mine.count("in"),
                     "out_of_scope": None if mine is None else mine.count("out")})
    return rows


def summary(cfg, cid, state, events, *, gaps=()) -> dict:
    """The per-loop dataflow of `cid` from its already-read `state` and ledger `events` (with the
    `gaps` of that read: with any, a missing follow-up, verdict or repeat may just be unread)."""
    files = _files(store.campaign_dir(cfg, cid))
    out = {"schema": SCHEMA, "campaign": cid, "recorded": bool(files), "gaps": list(gaps),
           "loops": []}
    if not files:
        return out
    spec_id = state.get("spec_id")
    filed, ends = {}, {}
    for e in events:
        if e.get("type") == "followup" and e.get("idea_id"):
            filed[e.get("key")] = e["idea_id"]
        elif e.get("type") == "run.end":
            ends[e.get("run_id")] = e

    docs: dict = {}                 # loop -> (packet, collation, inputs by persona, unreadable)
    for loop in sorted({n for _kind, n in files}):
        packet = collation = inputs = None
        unreadable = []
        path = files.get(("packet", loop))
        if path is not None:
            try:
                packet = _packet(_load(path, PK.SCHEMA_ID))
            except (OSError, *_BAD):
                unreadable.append(path.name)
        path = files.get(("findings", loop))
        if path is not None:
            try:
                collation, inputs = _collation(_load(path, CO.SCHEMA_ID), spec_id, filed)
            except (OSError, *_BAD):
                unreadable.append(path.name)
        docs[loop] = (packet, collation, inputs, unreadable)

    names = _personas(state, events)
    reviewers = set(names).union(*(d[2] for d in docs.values() if d[2]))
    runs = [r for r in _reviewer_runs(events) if r[1] in reviewers]
    for loop in sorted(set(docs) | {r[3] for r in runs if r[3] is not None}):
        packet, collation, inputs, unreadable = docs.get(loop) or (None, None, None, [])
        cutoff = None
        if ("findings", loop) in files:
            # runs after the loop's latest collation are not part of what it collated
            cutoff = max((pos for pos, e in enumerate(events)
                          if e.get("type") in _COLLATION_EVENTS and e.get("loop") == loop),
                         default=None)
        out["loops"].append({
            "loop": loop, "overwritten": _overwritten(events, loop), "packet": packet,
            "collation": collation,
            "reviewers": _reviewers(names, runs, ends, loop, cutoff, inputs),
            "unreadable": unreadable})
    return out
