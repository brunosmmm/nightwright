"""SPEC-0697: the terminal campaign index and the incremental evidence caches."""
import builtins
import datetime as dt
import io
import json
import os
import re
from pathlib import Path

import pytest
from test_dashboard_roadmap import seed_roadmap
from test_forecast import at, camp, cfg, past, running, ts  # noqa: F401 - `cfg` is a fixture
from test_gate_stats import _cfg, _gate

from nightwright import fileindex, specmeta
from nightwright.agentic import forecast as FC
from nightwright.agentic import gate_stats as GS
from nightwright.agentic import history as H
from nightwright.agentic import queue as Q
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import store as S
from nightwright.agentic import waits as WT

pytestmark = pytest.mark.fast

NOW = at(0)


@pytest.fixture
def cached(cfg, tmp_path):  # noqa: F811
    cfg["cache_dir"] = str(tmp_path / "cache")
    S._STATE_CACHE.clear()
    WT._PARSED.clear()
    return cfg


def fresh():
    """What a new process starts with."""
    S._STATE_CACHE.clear()
    WT._PARSED.clear()


def counted(monkeypatch, module, name):
    calls = []
    real = getattr(module, name)
    monkeypatch.setattr(module, name, lambda *a, **k: calls.append(a) or real(*a, **k))
    return calls


def reads(cfg):
    return Path(cfg["cache_dir"]) / "reads"


# ---- terminal index -------------------------------------------------------------------------

def listings(cfg):
    return [S.list_campaigns(cfg), S.list_campaigns(cfg, include_terminal=True),
            S.list_campaigns(cfg, include_terminal=True, project="O"),
            S.list_campaigns(cfg, include_terminal=True, state="MERGED")]


def test_an_indexed_terminal_campaign_is_not_parsed(cached, monkeypatch):
    past(cached, "done"), past(cached, "other", project="O"), running(cached, "live")
    first = listings(cached)
    fresh()
    parsed = counted(monkeypatch, S, "_load_state_cached")
    assert [r["id"] for r in S.list_campaigns(cached)] == ["live"]
    assert [Path(a[0]).parent.name for a in parsed] == ["live"]
    parsed.clear()
    assert [r["id"] for r in S.list_campaigns(cached, include_terminal=True, project="O")] \
        == ["other"]
    assert sorted(Path(a[0]).parent.name for a in parsed) == ["live", "other"]   # not "done"
    assert listings(cached) == first


def test_a_lost_damaged_or_stale_index_gives_the_same_listing(cached):
    past(cached, "done"), running(cached, "live")
    first = listings(cached)
    (index,) = reads(cached).glob("terminal-index-v2-*.json")
    for damage in ("{", "[]", '{"done": [1]}', None):
        index.unlink() if damage is None else index.write_text(damage)
        fresh()
        assert listings(cached) == first
        assert "done" in json.loads(index.read_text())
    st = S.read_state(cached, "done")
    S.write_state(cached, "done", {**st, "state": "IMPLEMENTING"})      # no longer terminal
    fresh()
    assert {r["id"] for r in S.list_campaigns(cached)} == {"done", "live"}
    assert "done" not in json.loads(index.read_text())


def test_an_unwritable_cache_dir_does_not_fail_a_listing(cached):
    past(cached, "done"), running(cached, "live")
    Path(cached["cache_dir"]).write_text("a file, not a directory")
    assert len(S.list_campaigns(cached, include_terminal=True)) == 2


def test_queue_payload_lists_campaigns_once(cached, monkeypatch):
    running(cached, "live"), camp(cached, "waiting", "QUEUED"), past(cached, "done")
    calls = counted(monkeypatch, S, "list_campaigns")
    doc = Q.queue_payload(cached)
    assert len(calls) == 1 and {i["campaign"] for i in doc["items"]} == {"live", "waiting"}
    assert Q.queue_payload(cached, project="nobody")["items"] == []
    only = Q.queue_payload(cached, state="IMPLEMENTING")["items"]
    assert [i["campaign"] for i in only] == ["live"]


# ---- ledger tail ----------------------------------------------------------------------------

def test_last_seq_reads_a_bounded_tail(tmp_path, monkeypatch):
    path = tmp_path / "ledger.jsonl"
    path.write_text("".join(json.dumps({"seq": n}) + "\n" for n in range(1, 5001)))
    seen = counted(monkeypatch, S.jsonl_tail, "_record")
    assert S._last_seq(path) == 5000
    assert len(seen) <= S._SEQ_TAIL + 2
    with open(path, "a") as f:
        f.write('{"seq": 3}\nnot json\n{"seq": 50')          # foreign, then truncated
    assert S._last_seq(path) == 5000
    path.write_text("")
    assert S._last_seq(path) == 0 and S._last_seq(tmp_path / "none") == 0


# ---- wait evidence --------------------------------------------------------------------------

def journal(cfg, lines, mode="w"):
    S.agentic_dir(cfg).mkdir(parents=True, exist_ok=True)
    with open(S.agentic_dir(cfg) / "runner.jsonl", mode) as f:
        f.write("".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines))


def life(start):
    """A journal with a silent restart, a drain, a `nw queue restart` and damaged lines."""
    def row(m, kind, **more):
        return {"ts": ts(start + m), "kind": kind, **more}
    return [row(0, "start", pid=1), row(1, "tick"), row(2, "tick"), "not json",
            row(9, "start", pid=2), {"kind": "tick", "ts": "never"}, row(10, "tick"),
            row(11, "draining"), row(12, "stop", pid=2, reason="code_changed"),
            row(13, "start", pid=3), row(14, "admission_blocked", ready=["a"]),
            row(15, "stop", pid=3), row(16, "restart", phase="done", old_pid=3),
            row(17, "start", pid=4), row(18, "crash", pid=4)]


def whole(cfg):
    """The evidence as it was read before: every line of the journal."""
    gaps = []
    rows = H._jsonl(S.agentic_dir(cfg) / "runner.jsonl", "runner.jsonl", gaps)
    return (*WT._parse_journal(rows, gaps),), gaps


def evidence(cfg):
    WT._PARSED.clear()
    got = WT.load_evidence(cfg, [], live=False)
    return (got.drains, got.stops, got.admissions), \
        [g for g in got.gaps if g.startswith("runner")]


def test_the_journal_is_read_once_and_appends_add_to_it(cached, monkeypatch):
    journal(cached, life(-100))
    assert evidence(cached) == whole(cached)
    folded = counted(monkeypatch, WT, "_journal_row")
    assert evidence(cached) == whole(cached) and folded == []
    tail = [{"ts": ts(-10), "kind": "tick"}, {"ts": ts(-5), "kind": "start", "pid": 9}]
    journal(cached, tail, "a")
    assert evidence(cached) == whole(cached) and len(folded) == 2
    for lines in (life(-100)[:5], life(-300)):              # truncated, then replaced
        journal(cached, lines)
        assert evidence(cached) == whole(cached)
    (cache,) = reads(cached).glob(f"runner-v{WT._EVIDENCE_VERSION}-*.json")
    cache.write_text("{")
    assert evidence(cached) == whole(cached)


def report(cfg, cid):
    return WT.campaign_report(cfg, cid, now=NOW, evidence=WT.Evidence())


def run_dir(cfg, cid, rid, **record):
    d = S.runs_dir(cfg, cid) / rid
    d.mkdir(parents=True, exist_ok=True)
    (d / "run.json").write_text(json.dumps(record))


def test_campaign_evidence_is_read_once(cached, monkeypatch):
    cid = past(cached, "done")
    run_dir(cached, cid, "r1", persona="implementer", started_at=ts(-1440), duration_s=600)
    run_dir(cached, cid, "r2", persona="reviewer", started_at=ts(-1400), verdict="odd")
    plain = report({**cached, "cache_dir": None}, cid)
    assert plain["totals"]["work_s"] and "run r2: verdict malformed" in plain["gaps"]
    assert report(cached, cid) == plain
    events = counted(monkeypatch, WT, "_ledger_row")
    runs = counted(monkeypatch, H, "campaign_run_rows")
    assert report(cached, cid) == plain
    assert events == [] and runs == []
    with open(S.campaign_dir(cached, cid) / "ledger.jsonl", "a") as f:
        f.write(json.dumps({"ts": ts(-100), "type": "note"}) + "\nbroken\n")
    got = report(cached, cid)
    assert len(events) == 1 and runs == [] and "ledger: line 8 unparsable" in got["gaps"]
    assert got == report({**cached, "cache_dir": None}, cid)

    run_dir(cached, cid, "r1", persona="implementer", started_at=ts(-1440), duration_s=60)
    changed = report(cached, cid)
    assert changed["totals"]["work_s"] < got["totals"]["work_s"]
    assert changed == report({**cached, "cache_dir": None}, cid)
    (S.campaign_dir(cached, cid) / "ledger.jsonl").unlink()
    assert report(cached, cid) == report({**cached, "cache_dir": None}, cid)


def test_the_forecast_is_the_same_with_the_caches_and_drops_gone_campaigns(cached):
    for i in range(5):
        past(cached, f"p{i}", day=i + 1)
    running(cached, "live")
    plain = FC.report({**cached, "cache_dir": None}, now=NOW)
    for _ in range(2):
        fresh()
        assert FC.report(cached, now=NOW) == plain
    before = len(list(reads(cached).glob(f"campaign-v{WT._EVIDENCE_VERSION}-*.json")))
    assert before
    for name in ("state.json", "ledger.jsonl"):
        (S.campaign_dir(cached, "live") / name).unlink()
    FC.build(cached, NOW)
    assert len(list(reads(cached).glob(f"campaign-v{WT._EVIDENCE_VERSION}-*.json"))) == before - 1


# ---- gate stats -----------------------------------------------------------------------------

def test_gate_records_are_read_once(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    cfg["cache_dir"] = str(tmp_path / "cache")
    d = S.campaigns_dir(cfg) / "c1"
    d.mkdir(parents=True)
    (d / "state.json").write_text('{"project": "P"}')
    _gate(d / "gates", "1-unit", "unit", 10, 20, 512)
    _gate(d / "gates", "2-unit", "unit", 30, 40, 1024)
    plain = GS.collect({**cfg, "cache_dir": None})
    assert len(plain) == 2 and GS.collect(cfg) == plain
    read = counted(monkeypatch, GS, "_read")
    assert GS.collect(cfg) == plain and read == []
    _gate(d / "gates", "3-unit", "unit", 50, 60, 2048)
    assert len(GS.collect(cfg)) == 3 and len(read) == 1
    (d / "gates" / "1-unit.json").unlink()
    assert len(GS.collect(cfg)) == 2
    (index,) = reads(cfg).glob("gate-stats-v1-*.json")
    assert not any(k.endswith("1-unit.json") for k in json.loads(index.read_text()))
    index.write_text("{")
    assert GS.collect(cfg) == GS.collect({**cfg, "cache_dir": None})


# ---- YAML -----------------------------------------------------------------------------------

def test_agentic_yaml_goes_through_the_shared_loader():
    root = Path(S.__file__).parent
    excluded = {"personas", "persona_registry", "events"}
    found = [str(p.relative_to(root)) for p in root.rglob("*.py")
             if not excluded & {p.stem, *p.relative_to(root).parts[:-1]}
             and re.search(r"\byaml\.(safe_load|load)\(", p.read_text())]
    assert found == []


def test_an_idea_lookup_parses_only_that_ideas_terminal_campaigns(cached, monkeypatch):
    for n in (1, 2):
        past(cached, f"idea{n}", kind="idea", idea={"id": f"IDEA-{n}"})
    past(cached, "spec")
    fresh()
    S.list_campaigns(cached, include_terminal=True)             # builds the index
    fresh()
    parsed = counted(monkeypatch, S, "_load_state_cached")
    got = S.list_campaigns(cached, include_terminal=True, idea_id="idea-2")
    assert [r["id"] for r in got] == ["idea2"]
    assert [Path(a[0]).parent.name for a in parsed] == ["idea2"]


# ---- one view per command -------------------------------------------------------------------

def test_a_view_scans_once_and_parses_only_the_campaigns_it_keeps(cached, monkeypatch):
    past(cached, "done"), past(cached, "other", project="O"), running(cached, "live")
    want = listings(cached)
    fresh()
    scans = counted(monkeypatch, S, "_entries")
    parsed = counted(monkeypatch, S, "_load_state_cached")
    with S.one_listing():
        assert [r["id"] for r in S.list_campaigns(cached)] == ["live"]
        assert [r["id"] for r in S.list_campaigns(cached, include_terminal=True, project="O")] \
            == ["other"]
        assert sorted(Path(a[0]).parent.name for a in parsed) == ["live", "other"]   # not "done"
        assert listings(cached) == want
    assert len(scans) == 1 and len(parsed) == 3


def test_a_campaign_removed_during_a_view_is_left_out(cached):
    past(cached, "done"), running(cached, "live")
    S.list_campaigns(cached, include_terminal=True)
    fresh()
    with S.one_listing():
        S.list_campaigns(cached)
        (S.campaign_dir(cached, "done") / "state.json").unlink()
        assert [r["id"] for r in S.list_campaigns(cached, include_terminal=True)] == ["live"]


def test_passed_checks_come_from_the_index(cached, monkeypatch):
    past(cached, "done", deferrals=[{"key": "k1", "idea_id": "IDEA-7", "passed": {"date": "d"}},
                                    {"key": "k2", "idea_id": "IDEA-8"}])
    running(cached, "live")
    want = Q._passed_checks(cached)
    assert list(want) == ["IDEA-7"] and "done k1" in want["IDEA-7"][0]
    fresh()
    parsed = counted(monkeypatch, S, "_load_state_cached")
    assert Q._passed_checks(cached) == want
    assert [Path(a[0]).parent.name for a in parsed] == ["live"]
    st = S.read_state(cached, "done")
    st["deferrals"][1]["passed"] = {"date": "d"}
    S.write_state(cached, "done", st)
    assert sorted(Q._passed_checks(cached)) == ["IDEA-7", "IDEA-8"]


def test_a_queue_view_scans_once_whatever_waits(cached, monkeypatch):
    for n in range(4):
        camp(cached, f"w{n}", "QUEUED", after=[{"ref": f"IDEA-{n}", "kind": "idea"}])
        past(cached, f"p{n}", kind="idea", idea={"id": f"IDEA-{n}"})
    scans = counted(monkeypatch, S, "_entries")
    Q.queue_payload(cached)
    assert len(scans) == 1


def test_an_exported_hint_finds_the_ideas_campaign(cached):
    from nightwright.workflow import exported_hint
    past(cached, "done", kind="idea", idea={"id": "IDEA-7"})
    assert exported_hint(cached, "P-0001", "accepted", "IDEA-7") == "nw spec pull-status P-0001"
    assert exported_hint(cached, "P-0001", "accepted", "IDEA-8").endswith("nw queue add P-0001")


def test_a_slim_listing_leaves_out_only_the_reports_of_finished_campaigns(cached, monkeypatch):
    bulky = {k: {"text": "x"} for k in S.BULKY}
    past(cached, "done", **bulky), past(cached, "old"), running(cached, "live", **bulky)
    full = S.list_campaigns(cached, include_terminal=True)
    want = [{k: v for k, v in st.items() if st["id"] == "live" or k not in S.BULKY}
            for st in full]
    assert S.list_campaigns(cached, include_terminal=True, slim=True) == want
    fresh()
    parsed = counted(monkeypatch, S, "_load_state_cached")
    assert S.list_campaigns(cached, include_terminal=True, slim=True) == want
    assert [Path(a[0]).parent.name for a in parsed] == ["live"]
    with S.one_listing():
        assert S.list_campaigns(cached, include_terminal=True, slim=True) == want
        assert S.list_campaigns(cached, include_terminal=True) == full     # still whole
    with S.one_listing(hold_terminal=True):
        assert S.list_campaigns(cached, include_terminal=True, slim=True) == full
    (pack,) = reads(cached).glob("terminal-slim-v*.json")
    for damage in ("{", '{"done": [1]}', None):
        pack.unlink() if damage is None else pack.write_text(damage)
        assert S.list_campaigns(cached, include_terminal=True, slim=True) == want
    S.write_state(cached, "done", {**S.read_state(cached, "done"), "title": "changed"})
    assert "changed" in [st.get("title")
                         for st in S.list_campaigns(cached, include_terminal=True, slim=True)]


def test_a_callers_own_campaigns_are_not_listed_again(cached, monkeypatch):
    past(cached, "done", kind="idea", idea={"id": "IDEA-7"},
         deferrals=[{"key": "k", "idea_id": "IDEA-8", "passed": {"date": "d"}}])
    own = S.list_campaigns(cached, include_terminal=True)
    scans = counted(monkeypatch, S, "_entries")
    with Q.read_once(memo={"reuse parsed": True,
                           ("campaigns", str(S.campaigns_dir(cached))): own}):
        assert Q._campaigns(cached, spec_id=own[0]["spec_id"]) == own
        assert list(Q._passed_checks(cached)) == ["IDEA-8"]
    assert scans == []


def test_a_second_roadmap_build_opens_no_spec_or_ideas_file(tmp_path, monkeypatch):
    """SPEC-0697: a new process on unchanged files takes them from the index."""
    cfg = seed_roadmap(tmp_path)["cfg"]
    org = tmp_path / "some-ideas.org"
    org.write_text("* IDEA one\n:PROPERTIES:\n:ID: IDEA-1\n:END:\n")
    cfg.update(org_ideas_file=str(org), org_files=[str(org)],
               org_idea_keywords=["IDEA", "|", "DONE"])
    specs = sorted(Path(cfg["specs_dir"]).glob("[0-9]*.md"))
    for path in [org, *specs]:                          # old enough to be kept
        os.utime(path, (1_700_000_000, 1_700_000_000))
    fileindex.use(tmp_path / "index")                   # conftest turns it off again
    first = RV.build(cfg)
    assert first["summary"]["ideas"] == 1
    fileindex.flush()
    specmeta._SPECS.clear()
    Q._TITLE_CACHE.clear()
    opened, real = [], io.open

    def spy(file, *a, **k):
        opened.append(str(file))
        return real(file, *a, **k)
    monkeypatch.setattr(io, "open", spy)
    monkeypatch.setattr(builtins, "open", spy)
    again = RV.build(cfg)
    assert again["sections"] == first["sections"] and again["summary"] == first["summary"]
    assert not {str(p) for p in [org, *specs]} & set(opened)
