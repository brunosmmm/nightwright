"""Pending-work digest core (SPEC-0605): `nw digest --pending`.

`build()` is a pure, read-only collector returning the `nw.digest.v1` dict; it writes
nothing. The CLI owns the cache files under `<cache_dir>/digest/` (`last.<scope>.json`, and
`prose.<scope>.json` for the opt-in model paragraph). Facts are deterministic; the model only
paraphrases them on request and never alters them.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import subprocess
from pathlib import Path

from rich.text import Text

SCHEMA = "nw.digest.v1"
DEFAULTS = {"stale_days": 14}
PROSE_DEFAULTS = {"command": ["claude", "-p"], "max_age_s": 86400, "timeout_s": 120}
_SCOPE_RE = re.compile(r"[^A-Za-z0-9._-]")


def settings(cfg) -> dict:
    d = cfg.get("digest")
    d = d if isinstance(d, dict) else {}
    out = {**DEFAULTS, **{k: v for k, v in d.items() if k != "prose"}}
    p = d.get("prose")
    out["prose"] = {**PROSE_DEFAULTS, **(p if isinstance(p, dict) else {})}
    return out


def _num(v, default):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if f >= 0 and not isinstance(v, bool) else default


# ---- time ------------------------------------------------------------------------------------

def _parse_ts(ts) -> dt.datetime | None:
    """ISO datetime or a bare date (or org `[2026-11-28 Sat]`); naive is local time."""
    if not ts or not isinstance(ts, str):
        return None
    m = re.search(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?", ts)
    if not m:
        return None
    raw = m.group(0).replace("Z", "+00:00")
    try:
        t = dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    return t if t.tzinfo else t.astimezone()


def _age_s(ts, now) -> int:
    t = _parse_ts(ts)
    return max(0, int((now - t).total_seconds())) if t else 0


# ---- items -----------------------------------------------------------------------------------

def _item(kind, key, title, detail, cls, ref, age_s, command) -> dict:
    return {"kind": kind, "key": key, "title": title, "detail": detail, "class": cls,
            "ref": ref, "age_s": int(age_s), "command": command}


def _escalations(cfg, now, project):
    from .agentic import escalations as ESC
    from .rules import INTERNAL_PROJECT
    items, folded = [], set()
    for rec in ESC.open_live(cfg):
        if project and (rec.get("project") or INTERNAL_PROJECT) != project:
            continue
        cid = rec.get("campaign")
        if cid:
            folded.add(cid)
        q = " ".join(str(rec.get("question") or "").split())
        detail = q + (f" (campaign {cid} parked)" if cid else "")
        items.append(_item("open_escalation", f"escalation:{rec['id']}", f"{rec['id']}: {q[:80]}",
                           detail, "needs_you", {"escalation": rec["id"], "campaign": cid},
                           _age_s(rec.get("created"), now), f"nw escalations show {rec['id']}"))
    return items, folded


def _parked(states, folded, cfg, now):
    from .agentic import events as EV
    from .agentic import queue as Q
    items = []
    sett = EV.settings(cfg)
    for st in states:
        if st.get("id") in folded:
            continue
        view = Q.park_view(cfg, st, now, sett)
        reason = (st.get("park") or {}).get("reason") or "unknown"
        cls = "needs_you" if view["owner"] == "human" else "fyi"
        cid = st["id"]
        idea = (st.get("idea") or {}).get("id") or (st.get("idea_link") or {}).get("id")
        detail = f"parked: {reason} ({view['owner']})" + (
            f"; decided: {view['decision']['text']}" if view.get("decision") else "")
        items.append(_item("parked_campaign", f"campaign:{cid}", f"{cid} parked: {reason}", detail,
                           cls, {"campaign": cid, "spec_id": st.get("spec_id"), "idea": idea},
                           view.get("parked_for_s") or 0, f"nw campaign show {cid}"))
    return items


def _stale_specs(internal, live_spec_ids, cfg, now):
    days = _num(settings(cfg)["stale_days"], DEFAULTS["stale_days"])
    items = []
    for row in internal:
        if row.get("status") != "in-progress" or row.get("id") in live_spec_ids:
            continue
        age = _age_s(row.get("updated"), now)
        if not row.get("updated") or age <= days * 86400:
            continue
        items.append(_item("stale_spec", f"spec:{row['id']}", f"{row['id']}: {row.get('title', '')}",
                           f"in-progress, last updated {row['updated']}", "fyi",
                           {"spec_id": row["id"]}, age, f"nw spec status {row['id']}"))
    return items


def _ideas(rows, cfg, now, project):
    """Open ideas with an empty Summary and neither a spec nor a hand-off (an idea that
    already has a governing spec no longer needs one)."""
    from .explore import idea_summary_text
    from .report import collect_idea_tasks
    cand = [r for r in rows if r.get("state") and not r.get("spec") and not r.get("handed_off")]
    if not cand:
        return []
    tasks = {(t.properties.get("ID") or t.id): t
             for t in collect_idea_tasks(cfg, all_done=False, project=project)}
    items = []
    for r in cand:
        t = tasks.get(r["id"])
        if t is None or idea_summary_text(cfg, t):
            continue
        items.append(_item("idea_no_summary", f"idea:{r['id']}", f"{r['id']}: {r.get('heading', '')}",
                           f"{r['state']} idea with no Summary", "fyi", {"idea": r["id"]},
                           _age_s(r.get("updated") or r.get("created"), now),
                           f"nw idea show {r['id']}"))
    return items


def _clocked(rows):
    hours: dict[str, float] = {}
    for r in rows:
        spec = (r.get("spec") or "").strip()
        h = r.get("clocked_hours") or 0
        if spec and h:
            hours[spec] = hours.get(spec, 0.0) + h
    return [{"spec_id": s, "hours": round(h, 4)} for s, h in sorted(hours.items()) if h > 0]


def _order(items):
    items.sort(key=lambda i: (i["class"] != "needs_you", -i["age_s"], i["key"]))
    return items


def fingerprint(items) -> str:
    lines = sorted(f"{i['key']}|{i['class']}" for i in items)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def build(cfg, *, project=None, now=None) -> dict:
    """The `nw.digest.v1` payload. Pure: reads existing sources, writes nothing. A failing
    source drops its own items and adds an `errors` entry; it never aborts the digest."""
    from .agentic import store
    from .rules import INTERNAL_PROJECT
    now = now or dt.datetime.now().astimezone()
    errors, items = [], []

    def run(source, fn, default=None):
        try:
            return fn()
        except Exception as e:                          # noqa: BLE001 — one source must not sink the digest
            errors.append({"source": source, "error": str(e) or type(e).__name__})
            return default

    esc, folded = run("escalations", lambda: _escalations(cfg, now, project), ([], set()))
    items += esc
    campaigns = run("campaigns", lambda: store.list_campaigns(cfg), None)
    if campaigns is not None:
        parked = [s for s in campaigns if s.get("state") == "PARKED"
                  and (not project or (s.get("project") or INTERNAL_PROJECT) == project)]
        items += run("parked_campaigns", lambda: _parked(parked, folded, cfg, now), [])
    hub = run("hub", lambda: _hub(cfg, project), None)
    clocked = []
    if hub is not None:
        if campaigns is not None and (not project or project == INTERNAL_PROJECT):
            live = {s.get("spec_id") or (s.get("spec") or {}).get("id") for s in campaigns}
            items += run("stale_specs", lambda: _stale_specs(hub["internal"], live, cfg, now), [])
        items += run("ideas", lambda: _ideas(hub["ideas"], cfg, now, project), [])
        clocked = run("clocked", lambda: _clocked(hub["ideas"]), [])

    _order(items)
    needs = [i for i in items if i["class"] == "needs_you"]
    fyi = [i for i in items if i["class"] == "fyi"]
    first = (needs or fyi or [None])[0]
    out = {
        "schema": SCHEMA,
        "generated_at": now.isoformat(timespec="seconds"),
        "scope": {"project": project},
        "needs_you": needs,
        "fyi": fyi,
        "counts": {"needs_you": len(needs), "fyi": len(fyi)},
        "next_action": {"key": first["key"], "command": first["command"]} if first else None,
        "clocked": clocked,
        "fingerprint": fingerprint(items),
        "prose": None,
    }
    if errors:
        out["errors"] = errors
    return out


def _hub(cfg, project):
    from .report import hub_payload
    return hub_payload(cfg, tasks_slice="none", project=project)


# ---- cache (CLI-owned; build() never writes) --------------------------------------------------

def scope_key(project) -> str:
    return _SCOPE_RE.sub("_", project) if project else "all"


def cache_path(cfg, kind, project) -> Path:
    return Path(cfg["cache_dir"]) / "digest" / f"{kind}.{scope_key(project)}.json"


def _write_json(path: Path, obj) -> None:
    from .export import _atomic_write
    _atomic_write(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def write_last(cfg, payload) -> Path:
    path = cache_path(cfg, "last", (payload.get("scope") or {}).get("project"))
    _write_json(path, payload)
    return path


def read_prose(cfg, project) -> dict | None:
    try:
        d = json.loads(cache_path(cfg, "prose", project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get("text"), str) else None


def _prose_view(cached, fp) -> dict:
    return {"text": cached["text"], "generated_at": cached.get("generated_at"),
            "stale": cached.get("fingerprint") != fp, "model": cached.get("model")}


def _run_model(argv, prompt, timeout_s) -> str:
    try:
        p = subprocess.run(list(argv), input=prompt, capture_output=True, text=True,
                           timeout=timeout_s, check=False)
    except FileNotFoundError:
        raise RuntimeError(f"model command not found: {argv[0]}") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"model command timed out after {timeout_s:g}s") from None
    out = (p.stdout or "").strip()
    if p.returncode != 0 or not out:
        raise RuntimeError(f"model command failed (exit {p.returncode}): "
                           f"{(p.stderr or '').strip()[:200] or 'no output'}")
    return out


def _prompt(payload) -> str:
    facts = {k: payload[k] for k in ("scope", "needs_you", "fyi", "counts", "next_action")}
    return ("Summarise this pending-work digest for its owner in one short paragraph. "
            "Lead with what needs them. Use only the facts below; add none.\n\n"
            + json.dumps(facts, indent=2, ensure_ascii=False))


def attach_prose(cfg, payload, *, generate=False, refresh=False, now=None) -> dict:
    """Attach the cached model paragraph to `payload` (in place). The model runs only when
    `generate` and the cache is missing, stale by fingerprint, older than `prose.max_age_s`,
    or `refresh`. Failures leave the cache (or None) and add a `prose` entry to `errors`."""
    now = now or dt.datetime.now().astimezone()
    project = (payload.get("scope") or {}).get("project")
    fp = payload["fingerprint"]
    conf = settings(cfg)["prose"]
    cached = read_prose(cfg, project)
    if generate:
        fresh = (cached is not None and cached.get("fingerprint") == fp
                 and _age_s(cached.get("generated_at"), now)
                 <= _num(conf["max_age_s"], PROSE_DEFAULTS["max_age_s"]))
        if refresh or not fresh:
            argv = conf["command"]
            try:
                if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
                    raise RuntimeError("digest.prose.command must be a non-empty argv list")
                text = _run_model(argv, _prompt(payload),
                                  _num(conf["timeout_s"], PROSE_DEFAULTS["timeout_s"]))
            except (RuntimeError, OSError) as e:
                payload.setdefault("errors", []).append({"source": "prose", "error": str(e)})
            else:
                cached = {"text": text, "generated_at": now.isoformat(timespec="seconds"),
                          "fingerprint": fp, "model": " ".join(argv)}
                _write_json(cache_path(cfg, "prose", project), cached)
    payload["prose"] = _prose_view(cached, fp) if cached else None
    return payload


# ---- text ------------------------------------------------------------------------------------

def _age_text(s) -> str:
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{s // n}{unit}"
    return f"{s}s"


def work_namer(cfg):
    """SPEC-0693: `ref -> ready names` (with `tag`), {} for an item with no work behind it."""
    from . import worknames as WN
    namer = WN.Namer(cfg)

    def names(ref: dict) -> dict:
        from .agentic import store
        if (cid := ref.get("campaign")) and store.campaign_state(cfg, cid) is not None:
            found = namer.campaign(cid)
        elif sid := ref.get("spec_id"):
            found = namer.spec(None, sid)
        elif iid := ref.get("idea"):
            found = namer.idea(iid)[0]
        elif eid := ref.get("escalation"):
            from .agentic import escalations as ESC
            try:
                project = ESC.read(cfg, eid).get("project")
            except (OSError, ValueError):
                return {}
            return {"tag": WN.project_tag(project, cfg=cfg)} if project else {}
        else:
            return {}
        return {**found, "tag": WN.project_tag(found.get("project"), cfg=cfg)}

    return names


def render(payload, names=None):
    """The digest as text; with `names` (`work_namer`) a `rich.Text` whose items and `clocked:`
    lines carry tag and name."""
    from .worknames import tag_and_name
    out = []
    for title, key in (("Needs you", "needs_you"), ("FYI", "fyi")):
        rows = payload[key]
        if not rows:
            continue
        out.append(f"{title} ({len(rows)})")
        for i in rows:
            line = f"{i['title']}  [{_age_text(i['age_s'])}]"
            found = tag_and_name(names(i.get("ref") or {})) if names else None
            out.append(Text.assemble("  - ", found, "  ", line) if found else f"  - {line}")
            out.append(f"      {i['detail']}")
            out.append(f"      $ {i['command']}")
        out.append("")
    if not payload["needs_you"] and not payload["fyi"]:
        out.append("nothing pending")
    na = payload.get("next_action")
    if na:
        out.append(f"Next: {na['command']}")
    for c in payload.get("clocked") or []:
        found = tag_and_name(names({"spec_id": c["spec_id"]})) if names else None
        out.append(Text.assemble("clocked: ", found, f" {c['hours']:.2f}h") if found
                   else f"clocked: {c['spec_id']} {c['hours']:.2f}h")
    pr = payload.get("prose")
    if pr:
        out += ["", pr["text"] + ("  (stale)" if pr.get("stale") else "")]
    for e in payload.get("errors") or []:
        out.append(f"! {e['source']}: {e['error']}")
    if names is None:
        return "\n".join(out).rstrip()
    text = Text("\n").join(Text(x) if isinstance(x, str) else x for x in out)
    text.rstrip()
    return text
