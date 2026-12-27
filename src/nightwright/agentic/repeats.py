"""SPEC-0742: a test that keeps failing, or a stage whose time doubled, becomes a queued bug.

The runner tick calls `tick`; at most once per `EVERY` it reads the campaign ledgers written in
the last `LEDGER_DAYS`, per project, and files one `bug` idea with the evidence for each problem,
queued at default priority. A marker (`nwrep:<hex>`) deduplicates, a project gets at most
`DAILY_MAX` such ideas a local date, and `agentic.orders.file_repeats: false` turns it off
(`agentic.orders.enabled` does not matter).

`<agentic_dir>/repeats.json` (`nw.repeats.v1`, replaced atomically under `repeats.lock`) holds the
markers, the `filed` record the daily limit is counted from, and `since`, the first pass: no test
failure before it counts (SPEC-0748)."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import statistics
from pathlib import Path

from .. import explore as EX
from .. import org_write as OW
from ..export import _atomic_write
from . import flow as FL
from . import followups as FU
from . import history as H
from . import persona_defs as PD
from . import queue as Q
from . import redmain as RM
from . import store

SCHEMA = "nw.repeats.v1"
PREFIX = "nwrep:"
EVERY = dt.timedelta(minutes=15)
LEDGER_DAYS = 14
WINDOW = dt.timedelta(days=7)
TEST_CAMPAIGNS = 2          # distinct campaigns within WINDOW
BROKEN_TREE_IDS = 20        # a result with more distinct ids is not counted
STAGE_SAMPLES = 5           # per window, one per campaign
STAGE_RATIO = 2
STAGE_RISE_S = 60
DAILY_MAX = 3
EVIDENCE_SAMPLES = 10
_TEST_LINE = "- test: "

log = logging.getLogger("repeats")


def enabled(cfg) -> bool:
    raw = (cfg.get("agentic") or {}).get("orders")
    return not (isinstance(raw, dict) and raw.get("file_repeats") is False)


def path(cfg) -> Path:
    return store.agentic_dir(cfg) / "repeats.json"


def marker(project, kind: str, name: str) -> str:
    """`kind` is `test` or `stage`."""
    text = "\n".join((str(project), kind, name))
    return PREFIX + hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def tick(cfg, *, now=None) -> None:
    """One pass for the runner: a failure is logged and never breaks the tick."""
    try:
        if enabled(cfg):
            _pass(cfg, now or dt.datetime.now().astimezone())
    except (Exception, SystemExit):                          # noqa: BLE001
        log.exception("repeat pass failed")


# ---- state ---------------------------------------------------------------------------------------

def _fresh() -> dict:
    return {"schema": SCHEMA, "since": None, "checked_at": None, "markers": {}, "filed": []}


def _load(cfg, now) -> dict:
    """The state, a fresh one when absent; an unreadable or foreign file is moved aside."""
    p = path(cfg)
    if not p.is_file():
        return _fresh()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:                  # incl. UnicodeDecodeError
        doc = None
    if (isinstance(doc, dict) and doc.get("schema") == SCHEMA
            and isinstance(doc.get("markers"), dict) and isinstance(doc.get("filed"), list)
            and all(isinstance(m, dict) for m in doc["markers"].values())
            and all(isinstance(f, dict) for f in doc["filed"])):
        return doc
    p.replace(p.with_name(f"{p.name}.bad-{now.strftime('%Y%m%dT%H%M%S')}"))
    return _fresh()


def _save(cfg, doc: dict) -> None:
    _atomic_write(path(cfg), json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _entry(doc: dict, mark: str, project) -> dict:
    return doc["markers"].setdefault(mark, {"project": project, "idea_id": None, "filed_at": None,
                                            "campaign": None, "cutoff": None})


def _at(value):
    """An aware datetime of an ISO string (naive is local), else None."""
    try:
        when = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.astimezone()


def _latest(*values):
    found = [v for v in values if _at(v)]
    return max(found, key=_at) if found else None


def _cutoff(doc: dict, mark: str):
    return _at((doc["markers"].get(mark) or {}).get("cutoff"))


def _one_line(text) -> str:
    return " ".join(str(text).split())


# ---- ledgers -------------------------------------------------------------------------------------

def _campaigns(cfg, now) -> dict:
    """`{project: [(cid, state, events)]}` of the campaigns whose ledger was written in the last
    `LEDGER_DAYS`, terminal ones included."""
    root = store.campaigns_dir(cfg)
    since = (now - dt.timedelta(days=LEDGER_DAYS)).timestamp()
    out: dict = {}
    if not root.is_dir():
        return out
    for directory in sorted(root.iterdir()):
        cid = directory.name
        try:
            if (directory / "ledger.jsonl").stat().st_mtime < since:
                continue
            state = store.read_state(cfg, cid)
            project = state.get("project")
            if not project:
                continue
            events = store.read_ledger(cfg, cid)
        except (OSError, ValueError, AttributeError):
            continue
        out.setdefault(str(project), []).append((cid, state, events))
    return out


def _result_failures(result) -> tuple[set, set]:
    """`(failed, flaky)` ids of one gate result; empty when it says nothing about the tests."""
    none = (set(), set())
    if not isinstance(result, dict) or result.get("interrupted") or result.get("infra_error") \
            or result.get("infra"):
        return none
    summaries = [result.get("summary"), *(result.get("attempts") or [])]
    failed = {str(t) for s in summaries if isinstance(s, dict) for t in s.get("failing") or []}
    flaky = {str(t) for t in result.get("flaky") or []}
    if len(failed | flaky) > BROKEN_TREE_IDS:
        return none
    return failed, flaky


def _test_failures(cfg, rows) -> dict:
    """`{test: {cid: [evidence, oldest first]}}` over the gate events of one project. A failure
    that did not flake, in a gate that the campaign passed later, was the campaign's own: it fixed
    its code (SPEC-0748)."""
    out: dict = {}
    for cid, _, events in rows:
        passed: dict = {}                       # gate name -> when the campaign last passed it
        for event in events:
            when = _at(event.get("ts"))
            if event.get("type") == "gate" and when is not None:
                for result in event.get("results") or []:
                    if isinstance(result, dict) and result.get("ok") and not result.get("flaky"):
                        name = result.get("name")
                        passed[name] = max(when, passed.get(name, when))
        for event in events:
            when = _at(event.get("ts"))
            if event.get("type") != "gate" or when is None:
                continue
            for result in event.get("results") or []:
                failed, flaky = _result_failures(result)
                own = failed - flaky if failed and result.get("name") in passed \
                    and passed[result.get("name")] > when else set()
                for test in (failed | flaky) - own:
                    log_file = result.get("log")
                    out.setdefault(test, {}).setdefault(cid, []).append({
                        "at": when, "gate": event.get("gate_seq"),
                        "how": "flaky" if test in flaky else "failed",
                        "log": str(store.campaign_dir(cfg, cid) / log_file) if log_file else "-"})
    for by_cid in out.values():
        for found in by_cid.values():
            found.sort(key=lambda e: e["at"])
    return out


def _stage_samples(cfg, rows, now) -> dict:
    """`{stage: {cid: [(at, seconds)]}}` of one project (`flow.node_samples`)."""
    out: dict = {}
    names: dict = {}
    for cid, state, events in rows:
        root = (state.get("repo") or {}).get("root")
        if root not in names:
            try:
                names[root] = tuple(PD.reviewer_names(root))
            except (ValueError, OSError):
                names[root] = ()
        try:
            runs, _ = H.campaign_run_rows(cfg, cid, state, events, now=now)
            samples = FL.node_samples(events, runs, FL._persona_leaves(names[root]))
        except Exception:                                    # noqa: BLE001 - skip that one
            log.exception("stage times of %s", cid)
            continue
        for stage, found in samples.items():
            for ended, seconds in found:
                when = _at(ended)
                if when is not None:
                    out.setdefault(stage, {}).setdefault(cid, []).append((when, seconds))
    return out


# ---- marker upkeep -------------------------------------------------------------------------------

def _close_markers(doc: dict, ideas: dict, now) -> None:
    """A marker whose idea is closed or gone takes `cutoff = now` and is free to file again."""
    for m in doc["markers"].values():
        iid = m.get("idea_id")
        if not iid:
            continue
        task = ideas.get(iid)
        if task is None or task.is_done:
            m.update(idea_id=None, campaign=None, filed_at=None,
                     cutoff=store.now_iso(now))


def _red(cfg, doc: dict, project, now) -> set:
    """The tests of the project's open red episode. Their markers remember the episode, and take
    `cutoff = closed_at` once it closed (`now` when a later episode already replaced it)."""
    rec = RM.read(cfg, project) or {}
    number, is_open = rec.get("episode"), bool(rec.get("open"))
    tests = {str(t) for t in [*(rec.get("failing") or []), *(rec.get("failing_last") or [])]}
    closed_at = None
    if rec.get("closed_at") and not is_open:
        closed_at = _latest(rec["closed_at"])
    for m in doc["markers"].values():
        if m.get("project") != project or m.get("red") is None:
            continue
        if m["red"] == number and is_open:
            continue
        when = closed_at if m["red"] == number and closed_at else store.now_iso(now)
        m["cutoff"] = _latest(m.get("cutoff"), when)
        del m["red"]
    for test in tests:
        if is_open:
            _entry(doc, marker(project, "test", test), project)["red"] = number
        elif closed_at:                      # opened and closed between two passes
            m = _entry(doc, marker(project, "test", test), project)
            m["cutoff"] = _latest(m.get("cutoff"), closed_at)
    return tests if is_open else set()


def _prune(doc: dict, now) -> None:
    """Drop markers that no longer decide anything and `filed` entries of earlier dates."""
    oldest = now - dt.timedelta(days=LEDGER_DAYS)
    for mark, m in list(doc["markers"].items()):
        cut = _at(m.get("cutoff"))
        if not m.get("idea_id") and m.get("red") is None and (cut is None or cut < oldest):
            del doc["markers"][mark]
    today = _today(now)
    doc["filed"] = [f for f in doc["filed"] if str(f.get("date")) >= today]


def _today(now) -> str:
    return now.astimezone().date().isoformat()


def _open_repeat_ideas(cfg, ideas: dict) -> dict:
    """`{(project, test): idea id}` from the Summaries of the open `nwrep:` ideas."""
    out: dict = {}
    for iid, task in ideas.items():
        if task.is_done or PREFIX not in (task.heading or ""):
            continue
        for line in EX.read_idea_enrichment(cfg, task)["summary"].splitlines():
            if line.startswith(_TEST_LINE):
                out[(task.properties.get("PROJECT"), line[len(_TEST_LINE):].strip())] = iid
    return out


def _adopt(doc: dict, mark: str, project, idea_id, ideas: dict, now) -> None:
    """Take an open idea that already covers `mark` (lost state, or a crash before the save)."""
    _entry(doc, mark, project).update(idea_id=idea_id)
    task = ideas.get(idea_id)
    created = str(task.properties.get("CREATED") or "") if task is not None else ""
    if _today(now) in created and not any(f.get("idea_id") == idea_id for f in doc["filed"]):
        doc["filed"].append({"project": project, "idea_id": idea_id, "date": _today(now)})


# ---- candidates ----------------------------------------------------------------------------------

def _test_candidates(cfg, doc: dict, project, rows, red: set, ideas: dict, listed: dict,
                     now) -> list[dict]:
    qualifying = {}
    for test, by_cid in _test_failures(cfg, rows).items():
        if test in red:
            continue
        mark = marker(project, "test", test)
        cutoff = _at(_latest(doc.get("since"), (doc["markers"].get(mark) or {}).get("cutoff")))
        recent = {}
        for cid, found in by_cid.items():
            kept = [e for e in found if now - WINDOW < e["at"] <= now
                    and (cutoff is None or e["at"] > cutoff)]
            if kept:
                recent[cid] = kept[-1]
        if len(recent) < TEST_CAMPAIGNS or (doc["markers"].get(mark) or {}).get("idea_id"):
            continue
        found_id = listed.get((project, _one_line(test))) \
            or FU.find_marker(cfg, mark, open_only=True)
        if found_id:
            _adopt(doc, mark, project, found_id, ideas, now)
            continue
        qualifying[test] = recent
    groups: dict = {}
    for test in sorted(qualifying):
        key = (test.split("::", 1)[0], frozenset(qualifying[test]))
        groups.setdefault(key, []).append(test)
    out = []
    for tests in groups.values():
        by_cid: dict = {}
        for test in tests:
            for cid, ev in qualifying[test].items():
                if cid not in by_cid or ev["at"] > by_cid[cid]["at"]:
                    by_cid[cid] = ev
        more = f" (+{len(tests) - 1} more)" if len(tests) > 1 else ""
        lines = ["These tests failed or flaked in several campaigns.", ""]
        lines += [_TEST_LINE + _one_line(t) for t in tests]
        lines += ["", "Latest failing gate per campaign:"]
        lines += [f"- {cid}: {ev['at'].isoformat(timespec='seconds')}, gate {ev['gate']}, "
                  f"{ev['how']}, log {ev['log']}" for cid, ev in sorted(by_cid.items())]
        first = marker(project, "test", tests[0])
        out.append({
            "order": (0, -len(by_cid), -max(e["at"] for e in by_cid.values()).timestamp(),
                      tests[0]),
            "marks": [marker(project, "test", t) for t in tests],
            "headline": f"Test fails across campaigns: {_one_line(tests[0])}{more} {first}",
            "summary": "\n".join(lines)})
    return out


def _stage_candidates(cfg, doc: dict, project, rows, ideas: dict, now) -> list[dict]:
    out = []
    edge, start = now - WINDOW, now - 2 * WINDOW
    for stage, by_cid in _stage_samples(cfg, rows, now).items():
        mark = marker(project, "stage", stage)
        if (doc["markers"].get(mark) or {}).get("idea_id"):
            continue
        cutoff = _cutoff(doc, mark)
        current, previous = {}, {}
        for cid, found in by_cid.items():
            cur = [s for at, s in found if edge < at <= now and (cutoff is None or at > cutoff)]
            prev = [s for at, s in found if start < at <= edge]
            if cur:
                current[cid] = statistics.median(cur)
            if prev:
                previous[cid] = statistics.median(prev)
        if len(current) < STAGE_SAMPLES or len(previous) < STAGE_SAMPLES:
            continue
        cur_s = statistics.median(current.values())
        prev_s = statistics.median(previous.values())
        if cur_s < STAGE_RATIO * prev_s or cur_s - prev_s < STAGE_RISE_S:
            continue
        found_id = FU.find_marker(cfg, mark, open_only=True)
        if found_id:
            _adopt(doc, mark, project, found_id, ideas, now)
            continue
        days = [t.astimezone().date().isoformat() for t in (start, edge, now)]
        slowest = sorted(current.items(), key=lambda kv: (-kv[1], kv[0]))[:EVIDENCE_SAMPLES]
        lines = [f"The median time of stage `{stage}` at least doubled (one sample per campaign).",
                 "",
                 f"- current window {days[1]} to {days[2]}: median {round(cur_s)}s, "
                 f"{len(current)} samples",
                 f"- previous window {days[0]} to {days[1]}: median {round(prev_s)}s, "
                 f"{len(previous)} samples",
                 "", "Slowest current samples:"]
        lines += [f"- {cid}: {round(seconds)}s" for cid, seconds in slowest]
        out.append({
            "order": (1, -(cur_s / prev_s if prev_s else float("inf")), 0, stage),
            "marks": [mark],
            "headline": f"Stage {stage} doubled: {round(prev_s)}s to {round(cur_s)}s {mark}",
            "summary": "\n".join(lines)})
    return out


# ---- filing and queuing --------------------------------------------------------------------------

def _file(cfg, doc: dict, project, cand: dict, now) -> None:
    if sum(f.get("project") == project and f.get("date") == _today(now)
           for f in doc["filed"]) >= DAILY_MAX:
        return
    _, _, idea_id = OW.add_idea(cfg, cand["headline"], project=project, epic="none", kind="bug")
    doc["filed"].append({"project": project, "idea_id": idea_id, "date": _today(now)})
    for mark in cand["marks"]:
        _entry(doc, mark, project).update(idea_id=idea_id, filed_at=store.now_iso(now),
                                          campaign=None)
    try:
        # no org markup conversion: it would rewrite `__init__` and `**` inside test ids
        EX.set_summary(cfg, idea_id, cand["summary"], apply_markup=False)
    finally:
        _save(cfg, doc)                  # the idea exists: it must never be filed again


def _queue_pending(cfg, doc: dict) -> None:
    """Queue every filed idea that has no campaign yet and still has no spec."""
    pending: dict = {}
    for m in doc["markers"].values():
        if m.get("idea_id") and not m.get("campaign"):
            pending.setdefault((m["idea_id"], m.get("project")), []).append(m)
    for (idea_id, project), entries in pending.items():
        try:
            task = Q._idea_task(cfg, idea_id)
            if task is None or task.is_done or (task.properties.get("SPEC") or "").strip():
                continue
            cid = (task.properties.get("CAMPAIGN") or "").strip()
            if not cid:
                have = store.list_campaigns(cfg, include_terminal=True, idea_id=idea_id)
                cid = have[0]["id"] if have else ""
            if not cid:
                plan = Q.plan_add_idea(cfg, idea_id, project=project,
                                       priority=Q.PRIORITY_DEFAULT, set_epic="none")
                Q.apply_add_idea(cfg, plan, by="queue")
                cid = plan["campaign"]
            for m in entries:
                m["campaign"] = cid
            _save(cfg, doc)
        except (Exception, SystemExit):                      # noqa: BLE001 - a later pass retries
            log.exception("could not queue %s", idea_id)


def _pass(cfg, now) -> None:
    store.agentic_dir(cfg).mkdir(parents=True, exist_ok=True)
    with store._flocked(store.agentic_dir(cfg) / "repeats.lock"):
        doc = _load(cfg, now)
        checked = _at(doc.get("checked_at"))
        if checked is not None and dt.timedelta(0) <= now - checked < EVERY:
            return
        doc["checked_at"] = store.now_iso(now)
        doc["since"] = doc.get("since") or store.now_iso(now)       # SPEC-0748
        _save(cfg, doc)                      # a pass that raises still waits its turn
        ideas = {(t.properties.get("ID") or t.id): t for t in Q._ideas(cfg)}
        _close_markers(doc, ideas, now)
        listed = _open_repeat_ideas(cfg, ideas)
        projects = _campaigns(cfg, now)
        marked = {str(m["project"]) for m in doc["markers"].values() if m.get("red") is not None}
        candidates = []
        for project in sorted(set(projects) | marked):
            rows = projects.get(project, [])
            red = _red(cfg, doc, project, now)
            candidates += [(project, c) for c in _test_candidates(
                cfg, doc, project, rows, red, ideas, listed, now)]
            candidates += [(project, c)
                           for c in _stage_candidates(cfg, doc, project, rows, ideas, now)]
        _prune(doc, now)
        _save(cfg, doc)
        for project, cand in sorted(candidates, key=lambda pc: (pc[0], pc[1]["order"])):
            _file(cfg, doc, project, cand, now)
        _queue_pending(cfg, doc)
