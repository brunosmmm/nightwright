"""The per-campaign drilldown (SPEC-0430): `GET /api/campaigns/<cid>` (`nw.dashboard.campaign.v1`:
state, the ledger timeline as `nw campaign log` renders it, the runs as `nw campaign runs` lists
them, the current run; SPEC-0433: the whole ledger as the `timeline.story` and its raw text per
seq; SPEC-0611: the full flow definition, the campaign's `nw.flow.overlay.v1` and the runs
older than the listed ones; SPEC-0794: `waits`, its working and waiting totals; SPEC-0622: `flow_medians`, when a reader is given; SPEC-0629: a parked
campaign's `handover`; SPEC-0647: the ledger's structured `facts`; SPEC-0994: the stored
pictures' `attachments`) and the live run tail behind `GET /api/campaigns/<cid>/tail` (`Tailer`,
the `nw campaign tail` renderer over `runs/<run>/stream.jsonl`).

Built per request, read-only (no lock, no write), every section failing alone. Not imported by
any queue-side module."""
from __future__ import annotations

import datetime as dt
import functools
import re

from ... import render as R
from .. import artifacts as ART
from .. import flow as FL
from .. import flowread as FLR
from .. import history as H
from .. import runfacts as RF
from .. import runs as RN
from .. import store
from .. import tail as TL
from .. import timeline as STORY
from .. import waits as WT
from .. import workers as WK

SCHEMA = "nw.dashboard.campaign.v1"
TIMELINE_N = 40
RUNS_N = 20
BACKLOG_LINES = 400
TEXT_MAX = RF.TEXT_MAX                  # SPEC-0647: a finding's or a fact's free text
CID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
RUN_KEYS = ("persona", "model", "status", "started_at", "duration_s", "cost_usd", "exit_code",
            "is_error", "timed_out", "verdict_status")


def clean(text) -> str:
    """Plain text safe to show: control characters other than tab removed (ANSI escapes too)."""
    return _CTRL.sub("", str(text if text is not None else ""))


def _cleaned(value):
    """`value` with every string in it cleaned."""
    if isinstance(value, dict):
        return {k: _cleaned(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_cleaned(v) for v in value]
    return clean(value) if isinstance(value, str) else value


def valid_cid(cid) -> bool:
    return isinstance(cid, str) and bool(CID_RE.match(cid))


JUDGEMENT_KEYS = ("status", "choice", "reason", "acs", "problems", "topic", "escalation_id",
                  "escalation_error", "at", "run_id")           # SPEC-0710


def read_state(cfg, cid) -> dict | None:
    """The campaign's state, or None when `cid` is invalid or names no campaign."""
    if not valid_cid(cid):
        return None
    try:
        st = store.read_state(cfg, cid)
    except (ValueError, OSError):
        return None
    return st if isinstance(st, dict) else None


def _error(e: BaseException) -> dict:
    return {"error": f"{type(e).__name__}: {e}"}


def _state(cfg, st: dict) -> dict:
    """The state block: `queue.row_view` (the fields every list view shares, SPEC-0356) plus the
    state, loop and park."""
    from .. import queue as Q
    rv = Q.row_view(cfg, st)
    park = st.get("park") if st.get("state") == "PARKED" else None
    return {"state": st.get("state"), "spec_id": st.get("spec_id"), "project": st.get("project"),
            "label": Q.campaign_label(st), "title": rv.get("title"),
            "loop": int((st.get("counters") or {}).get("loops", 0) or 0),
            "cost_usd": rv.get("cost_usd"), "cap_usd": rv.get("cap_usd"),
            "park": ({k: park.get(k) for k in ("reason", "detail", "escalated_from", "resume_to")}
                     if isinstance(park, dict) else None)}


def _timeline(cfg, cid) -> list[dict]:
    return [{"seq": ev.get("seq"), "ts": ev.get("ts"), "type": ev.get("type"),
             "by": ev.get("by"), "text": clean(R.campaign_event(ev).plain)}
            for ev in store.read_ledger(cfg, cid, tail=TIMELINE_N)]


def _story_and_raw(cfg, cid, st, events) -> tuple[dict, dict]:
    """SPEC-0433: `nw.campaign.story.v1` over the whole ledger (every text cleaned) and the
    raw `campaign_event` text of every event by seq."""
    doc = STORY.story(events, campaign=cid, state=st, now=store.now_iso(),
                      machine=WK.shown_place(cfg, None, events))
    for _, g, line in STORY.iter_lines(doc):
        line["text"] = clean(line.get("text"))
        for c in line.get("children") or []:
            c["text"] = clean(c.get("text"))
    for lp in doc.get("loops") or []:
        lp["header"] = clean(lp.get("header"))
        for g in lp.get("groups") or []:
            g["header"] = clean(g.get("header"))
    raw = {str(ev.get("seq")): clean(R.campaign_event(ev).plain) for ev in events}
    return doc, raw


def _runs(cfg, cid) -> list[dict]:
    """Every run, newest first; the document splits it at `RUNS_N`."""
    rows = sorted(RN.campaign_runs(cfg, cid), key=lambda r: str(r.get("run_id")))
    return [{"run": r.get("run_id"), **{k: r.get(k) for k in RUN_KEYS}} for r in reversed(rows)]


def current_run(cfg, cid) -> tuple[str | None, bool]:
    """`(run id, running)`: the newest running run, else the newest run, else None."""
    running = TL.running_runs(cfg, cid)
    if running:
        return running[0], True
    dirs = RN._run_dirs(cfg, cid)
    return (sorted(dirs)[-1] if dirs else None), False


def _waits(cfg, cid) -> dict:
    """The `waits` section: the totals, with the usage limits' wording (SPEC-0872)."""
    doc = WT.campaign_report(cfg, cid)
    return {**doc["totals"], "limit_labels": doc["limit_labels"]}


def build(cfg, cid, reader=None, records=None) -> dict | None:
    """The drilldown document, or None for an invalid or unknown campaign. `reader`
    (`flowread.AggregateReader`) adds `flow_medians`; `records` is the server's
    `identity_doc.Records` (SPEC-0755)."""
    st = read_state(cfg, cid)
    if st is None:
        return None
    doc = {"schema": SCHEMA, "generated_at": store.now_iso(), "campaign": cid}
    runs = functools.cache(lambda: _runs(cfg, cid))
    # one ledger read for the story and the flow overlay
    ledger = functools.cache(lambda: H.read_ledger_with_gaps(cfg, cid))

    def overlay():
        events, gaps = ledger()
        return FLR.campaign_overlay(cfg, cid, st, events, now=dt.datetime.now().astimezone(),
                                    gaps=gaps, detail_max=TEXT_MAX)

    def artifacts():
        events, gaps = ledger()
        return ART.summary(cfg, cid, st, events, gaps=gaps)

    def medians():
        events, gaps = ledger()
        return FLR.campaign_medians(cfg, cid, st, events, reader,
                                    now=dt.datetime.now().astimezone(), gaps=gaps)

    def facts():
        root = (st.get("repo") or {}).get("root")
        return _cleaned(RF.facts(st, ledger()[0], now=dt.datetime.now().astimezone(),
                                 reviewers=FLR._reviewer_names(root),
                                 machine=WK.shown_place(cfg, None, ledger()[0])))

    def handover():
        from . import parked as PK                  # SPEC-0629: it reads this module
        return PK.handover(cfg, cid, st, ledger()[0])
    def judgement():                            # SPEC-0710: the latest one only
        from .. import park_judge as PJ
        rec = PJ.latest(st)
        return _cleaned({**{k: rec.get(k) for k in JUDGEMENT_KEYS},
                         "note": PJ.ASSERTION if rec.get("choice") == "defer" else None})

    def applied():                              # SPEC-0728
        from .. import park_apply as PA
        return _cleaned(PA.listing(cfg, st))
    def checks():                               # SPEC-0827
        from .. import postcheck as PC
        return _cleaned(PC.view(cfg, st))
    for key, fn in (*([("judgement", judgement)] if st.get("judgements") else []),
                    *([("postmerge_check", checks)]
                      if st.get("state") == "MERGED" and st.get("deferrals") else []),
                    *([("applied_judgements", applied)] if st.get("applied_judgements") else []),
                    ("state", lambda: _state(cfg, st)), ("handover", handover), ("timeline", lambda: _timeline(cfg, cid)),
                    ("runs", lambda: runs()[:RUNS_N]), ("older_runs", lambda: runs()[RUNS_N:]),
                    ("flow_definition", FL.full_definition), ("flow", overlay),
                    ("artifacts", artifacts), ("facts", facts),
                    ("waits", lambda: _waits(cfg, cid)),
                    *([("flow_medians", medians)] if reader is not None else [])):
        try:
            doc[key] = fn()
        except Exception as e:                           # noqa: BLE001 - one section fails alone
            doc[key] = _error(e)
    try:                                        # SPEC-0994: only a campaign with records has it
        from .. import attachments as ATT
        found = ATT.for_campaign(cfg, st)
        if found is not None:
            doc["attachments"] = _cleaned(found)
    except Exception as e:                               # noqa: BLE001 - fails alone
        doc["attachments"] = _error(e)
    try:
        doc["story"], doc["raw"] = _story_and_raw(cfg, cid, st, ledger()[0])
    except Exception as e:                               # noqa: BLE001 - fails alone
        doc["story"] = doc["raw"] = _error(e)
    try:
        doc["current_run"], doc["running"] = current_run(cfg, cid)
    except Exception as e:                               # noqa: BLE001
        doc["current_run"], doc["running"] = None, False
        doc["current_run_error"] = _error(e)["error"]
    from . import identity_doc as ID
    return ID.annotate(cfg, doc, records)               # SPEC-0692


class Tailer:
    """One live tail: `tail.Renderer` over a run's `stream.jsonl` from `offset`, as `nw campaign
    tail -f` renders it, in plain text. `poll()` returns the new lines; `ended()` is the CLI's
    end test. ValueError for an unknown run."""

    def __init__(self, cfg, cid, run=None, offset: int = 0):
        self.run_dir = TL.resolve(cfg, cid, run)
        self.run = self.run_dir.name
        req = TL.RP.read_json(self.run_dir / "request.json") or {}
        rj = TL.RP.read_json(self.run_dir / "run.json") or {}
        budget = req.get("max_budget_usd") or rj.get("max_budget_usd")
        self.renderer = TL.Renderer(cwd=req.get("cwd"), budget_usd=budget,
                                    price_lookup=TL._price_lookup(cfg))
        self.stream = self.run_dir / "stream.jsonl"
        self.offset = max(0, int(offset or 0))
        self.persona = req.get("persona") or rj.get("persona")
        self.header = clean(f"run {self.run} · persona {self.persona or '?'} · model "
                            f"{req.get('model') or rj.get('model') or '?'}"
                            + (f" · budget {TL._usd(budget)}" if budget else ""))
        self.streaming = TL.RP.is_stream(self.run_dir) or self.stream.is_file()

    def ended(self) -> bool:
        try:
            return TL._ended(self.run_dir)
        except OSError:
            return True

    def status(self) -> str:
        try:
            return "done" if (self.run_dir / "run.json").is_file() else \
                str(TL.RP.run_status(self.run_dir))
        except OSError:
            return "?"

    def poll(self, *, final: bool = False) -> list[str]:
        """Rendered lines appended since the last poll (on `final`, a parseable last fragment
        too, as the CLI does once the run ended)."""
        raw, self.offset = TL.read_lines(self.stream, self.offset)
        if final:
            frag = TL._fragment(self.stream, self.offset)
            if frag:
                try:
                    import json
                    if isinstance(json.loads(frag), dict):
                        raw.append(frag)
                except ValueError:
                    pass
        out: list[str] = []
        for line in raw:
            out.extend(clean(t.plain) for t in self.renderer.feed_line(line))
        out.extend(clean(t.plain) for t in self.renderer.flush_prose())
        return out

    def summary_lines(self) -> list[str]:
        """For a run without stream capture: its result line, as the CLI shows it."""
        obj = TL.RP.read_json(self.run_dir / "result.json")
        if isinstance(obj, dict):
            return [clean(self.renderer.result_line(obj).plain)]
        return ["no stream.jsonl: this run was launched without stream capture"]
