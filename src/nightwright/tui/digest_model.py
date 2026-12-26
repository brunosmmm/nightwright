"""View model of the desk's Digest tab (SPEC-0607). No Textual import.

The tab reads the cache `nw digest --pending` writes (`last.all.json`, `prose.all.json`) and
nothing else on its own: `digest_signature` and `load_snapshot` are the only functions the
poll timer and repaints reach. `refresh_facts` (key `r`) and `generate_prose` (key `R`) are the
only ones that build the digest or can start the model, and the widget calls them from explicit
actions only.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
from dataclasses import dataclass, field

from rich.text import Text

from .. import digest

STALE_S = 3600          # a snapshot older than this is marked stale (a starting value)


@dataclass(frozen=True)
class Snapshot:
    payload: dict           # the nw.digest.v1 dict, `prose` attached
    signature: tuple
    age_s: int | None       # now - generated_at at load time (None when unparseable)
    names: dict = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class DigestRow:
    key: str
    cls: str                # needs_you | fyi
    kind: str
    title: str
    age_s: int              # the item's age at the snapshot's `generated_at`
    detail: str
    command: str
    campaign: str | None
    names: dict = field(default_factory=dict, compare=False)     # SPEC-0693: ready, with `tag`


def _stat(path):
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def digest_signature(cfg) -> tuple:
    """Two `stat()` calls: the only thing the poll timer runs."""
    return (_stat(digest.cache_path(cfg, "last", None)),
            _stat(digest.cache_path(cfg, "prose", None)))


def payload_age(payload, now=None) -> int | None:
    """Seconds since the payload's `generated_at`, never negative; None when unparseable."""
    t = digest._parse_ts(payload.get("generated_at"))
    if t is None:
        return None
    now = now or dt.datetime.now().astimezone()
    return max(0, int((now - t).total_seconds()))


def _valid(d) -> bool:
    return (isinstance(d, dict) and d.get("schema") == digest.SCHEMA
            and isinstance(d.get("fingerprint"), str)
            and isinstance(d.get("needs_you"), list) and isinstance(d.get("fyi"), list))


def load_snapshot(cfg, now=None) -> Snapshot | None:
    """`last.all.json` plus the cached paragraph. None when the file is missing, is not JSON,
    is not a digest object or has another schema; the widget tells those apart by signature."""
    sig = digest_signature(cfg)             # first: a write landing during the read is seen next poll
    try:
        payload = json.loads(digest.cache_path(cfg, "last", None).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not _valid(payload):
        return None
    digest.attach_prose(cfg, payload, generate=False)
    return Snapshot(payload, sig, payload_age(payload, now), _names(cfg, payload))


def _names(cfg, payload) -> dict:
    """Item key -> ready names; a name never fails the snapshot."""
    try:
        resolve = digest.work_namer(cfg)
        found = {}
        for cls in ("needs_you", "fyi"):
            for it in payload.get(cls) or []:
                it = _dict(it)
                found[str(it.get("key") or "")] = resolve(_dict(it.get("ref")))
        return found
    except Exception:                       # noqa: BLE001
        return {}


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def rows(payload, names=None) -> list[DigestRow]:
    """`needs_you` items then `fyi` items, in payload order."""
    out = []
    for cls in ("needs_you", "fyi"):
        for it in payload.get(cls) or []:
            it = _dict(it)
            campaign = _dict(it.get("ref")).get("campaign")
            out.append(DigestRow(
                key=str(it.get("key") or ""), cls=cls, kind=str(it.get("kind") or ""),
                title=str(it.get("title") or ""),
                age_s=it.get("age_s") if isinstance(it.get("age_s"), int) else 0,
                detail=str(it.get("detail") or ""), command=str(it.get("command") or ""),
                campaign=campaign if isinstance(campaign, str) and campaign else None,
                names=(names or {}).get(str(it.get("key") or ""), {})))
    return out


def row_age(row: DigestRow, snapshot_age_s: int | None) -> int:
    """What the age column shows: the item's age at build time plus the snapshot's age."""
    return max(0, row.age_s) + (snapshot_age_s or 0)


def age_label(s) -> str:
    return "-" if s is None else digest._age_text(max(0, int(s)))


def header_text(snapshot: Snapshot, now=None) -> Text:
    """Recomputed from `generated_at` on every poll tick, so the age advances with no file read."""
    p = snapshot.payload
    age = payload_age(p, now)
    out = Text("generated ")
    out.append("at an unknown time" if age is None else f"{age_label(age)} ago")
    if age is not None and age > STALE_S:
        out.append("  stale", style="yellow")
    out.append(f"  ·  needs you {len(p.get('needs_you') or [])} · fyi {len(p.get('fyi') or [])}")
    na = p.get("next_action")
    if isinstance(na, dict) and na.get("command"):
        out.append(f"  ·  next: {na['command']}")
    return out


def prose_text(snapshot: Snapshot, now=None) -> Text:
    pr = snapshot.payload.get("prose")
    if not isinstance(pr, dict) or not isinstance(pr.get("text"), str):
        return Text("no summary yet - R writes one", style="dim")
    out = Text(pr["text"])
    age = payload_age({"generated_at": pr.get("generated_at")}, now)
    if age is not None:
        out.append(f"\n(written {age_label(age)} ago)", style="dim")
    if pr.get("stale"):
        out.append(" (stale: facts changed since)", style="yellow")
    return out


def clocked_text(payload) -> list[str]:
    out = []
    for c in payload.get("clocked") or []:
        c = _dict(c)
        h = c.get("hours")
        shown = f"{round(h, 2):g}h" if isinstance(h, (int, float)) else "?"
        out.append(f"{c.get('spec_id', '?')}  {shown}")
    return out


def errors_text(payload) -> list[str]:
    return [f"{_dict(e).get('source', '?')}: {_dict(e).get('error', '')}"
            for e in payload.get("errors") or []]


def refresh_facts(cfg, now=None) -> Snapshot:
    """Build, write `last.all.json` (the file the CLI writes) and attach the cached paragraph.
    Runs in a worker thread; the widget catches whatever it raises."""
    payload = digest.build(cfg, now=now)
    digest.write_last(cfg, payload)
    digest.attach_prose(cfg, payload, generate=False)
    return Snapshot(payload, digest_signature(cfg), payload_age(payload, now), _names(cfg, payload))


def generate_prose(cfg, snapshot: Snapshot, now=None) -> Snapshot:
    """The one explicit model call. A failing or missing command keeps the previous cache and
    adds a `prose` entry to `errors` (SPEC-0605); it never raises."""
    payload = copy.deepcopy(snapshot.payload)
    payload["errors"] = [e for e in payload.get("errors") or []
                         if _dict(e).get("source") != "prose"]
    if not payload["errors"]:
        del payload["errors"]
    try:
        digest.attach_prose(cfg, payload, generate=True, refresh=True)
    except Exception as e:      # noqa: BLE001 — the tab must outlive any model failure
        payload.setdefault("errors", []).append({"source": "prose", "error": str(e) or repr(e)})
        digest.attach_prose(cfg, payload, generate=False)
    return Snapshot(payload, digest_signature(cfg), snapshot.age_s, snapshot.names)


def prose_error(payload) -> str | None:
    for e in payload.get("errors") or []:
        if _dict(e).get("source") == "prose":
            return str(_dict(e).get("error") or "unknown error")
    return None
