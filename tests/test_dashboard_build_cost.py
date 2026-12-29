"""SPEC-0705: what one snapshot build reads, counted, and that its caches notice changed files."""
import json
import os

import pytest

from fixtures.dashboard_data import ACTIVE, MERGED, seed
from nightwright.agentic import history as H
from nightwright.agentic import queue as Q
from nightwright.agentic import readcache
from nightwright.agentic import store as S
from nightwright.agentic import waits as WT
from nightwright.agentic.dashboard import snapshot as SN

pytestmark = pytest.mark.fast


@pytest.fixture
def fx(tmp_path):
    return seed(tmp_path)


def counted(monkeypatch, mod, name):
    calls, real = [], getattr(mod, name)

    def wrapper(*a, **kw):
        calls.append((a, kw))
        return real(*a, **kw)
    monkeypatch.setattr(mod, name, wrapper)
    return calls


def test_one_build_lists_the_campaigns_once_and_resolves_a_profile_once(fx, monkeypatch):
    scans = counted(monkeypatch, S, "_entries")
    resolved = counted(monkeypatch, Q, "resolve_profile")
    SN.build(fx["cfg"])
    assert len(scans) == 1
    names = [a[1] if len(a) > 1 else None for a, _ in resolved]
    assert names.count("balanced") == 1             # five campaigns name it


def test_a_closed_campaign_out_of_the_window_costs_nothing_but_its_state(fx, monkeypatch):
    cfg = fx["cfg"]
    p = S.campaign_dir(cfg, MERGED) / "state.json"
    st = json.loads(p.read_text())
    st.update(updated_at="2020-01-01T00:00:00+00:00", profile="gone", kind="idea")
    p.write_text(json.dumps(st))
    ledgers = counted(monkeypatch, S, "read_ledger")
    resolved = counted(monkeypatch, Q, "resolve_profile")
    doc = SN.build(cfg)
    assert doc["delivered"] == []
    assert MERGED not in [a[1] for a, _ in ledgers]
    assert "gone" not in [a[1] for a, _ in resolved if len(a) > 1]


def test_a_changed_profile_file_is_seen_by_the_next_build(fx):
    cfg = fx["cfg"]
    d = cfg["config_dir"] + "/profiles"
    os.makedirs(d)

    def loops():
        return SN.build(cfg)["active"][0]["loops"]
    before = loops()
    with open(d + "/balanced.yaml", "w") as f:
        f.write("schema: nw.profile.v1\nloop_max: 17\n")
    assert before != "1/17" and loops() == "1/17"


def test_an_unchanged_ledger_is_parsed_once_and_a_changed_one_again(fx, monkeypatch):
    cfg = fx["cfg"]
    S.append_event(cfg, MERGED, "transition", {"from": "CLOSING", "to": "MERGED", "reason": "x"},
                   by="queue")
    SN.build(cfg)
    reads = counted(monkeypatch, S, "read_ledger")
    runs = counted(monkeypatch, H, "campaign_run_rows")
    segments = counted(monkeypatch, WT, "segments")
    SN.build(cfg)
    # the open run's own records are looked at live (SPEC-0229)
    whole = lambda: [a[1] for a, kw in reads if not kw.get("types")]    # noqa: E731
    assert whole() == [] and runs == []
    assert MERGED not in [a[0]["id"] for a, _ in segments]          # closed: kept whole
    S.append_event(cfg, ACTIVE, "transition", {"from": "IMPLEMENTING", "to": "GATING",
                                               "reason": "x"}, by="queue")
    moves = SN.build(cfg)["active"][0]["moves"]
    assert whole() == [ACTIVE] and [a[1] for a, _ in runs] == [ACTIVE]
    assert moves[-1]["to"] == "GATING"


# ---- the logs behind the wait causes ----------------------------------------------------------

T = "2026-12-01T10:%02d:00+00:00"


def _journal(*rows):
    return [{"ts": T % m, "kind": kind, "pid": 1, **more} for m, kind, more in rows]


ROWS = _journal((0, "start", {}), (1, "tick", {}), (2, "tick", {}), (3, "draining", {}),
                (4, "tick", {}), (5, "stop", {"reason": "code_changed"}), (6, "start", {}),
                (7, "admission_blocked", {"ready": ["a"]}), (8, "tick", {}), (9, "tick", {}),
                (10, "start", {}), (11, "stop", {"reason": "signal"}), (12, "tick", {}),
                (13, "restart", {"phase": "done", "old_pid": 1}), (14, "start", {}),
                (15, "crash", {}), (16, "draining", {}))
RED = [{"ts": T % 1, "type": "red_main", "project": "P", "data": {"episode": "e1"}},
       {"ts": T % 2, "type": "note", "project": "P", "data": {"text": "x"}},
       {"ts": T % 3, "type": "red_main_cleared", "project": "P", "data": {"episode": "e1"}},
       {"ts": T % 4, "type": "red_main", "project": "P", "data": {"episode": "e2"}}]


def _write(path, rows, mode="w"):
    with open(path, mode) as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


def _evidence(cfg):
    ev = WT.load_evidence(cfg, [])
    return ev.drains, ev.stops, ev.admissions, ev.red, ev.gaps


def _afresh(cfg):
    """What a first read gives: nothing kept in memory or on disk (SPEC-0697)."""
    WT._PARSED.clear()
    for name in ("runner", "events"):
        readcache.cache_file(cfg, name, WT._EVIDENCE_VERSION,
                             S.agentic_dir(cfg) / f"{name}.jsonl").unlink(missing_ok=True)
    return _evidence(cfg)


@pytest.fixture
def cfg(tmp_path):
    S.agentic_dir({"data_dir": str(tmp_path)}).mkdir(parents=True)
    return {"data_dir": str(tmp_path), "cache_dir": str(tmp_path / "cache")}


def test_logs_read_as_they_grow_equal_logs_read_whole(cfg):
    root = S.agentic_dir(cfg)
    for n in range(1, len(ROWS) + 1):
        _write(root / "runner.jsonl", ROWS[n - 1:n], "a" if n > 1 else "w")
        _write(root / "events.jsonl", RED[n - 1:n], "a" if n > 1 else "w")
        assert _evidence(cfg) == _whole(cfg, ROWS[:n]), n
    drains, stops, admissions, red, gaps = _evidence(cfg)
    assert [d[2] for d in drains] == ["draining", "draining", "restarting", "restarting",
                                      "restarting"]
    assert len(stops) == 1 and len(admissions) == 1 and gaps == []
    assert [(r[1] is None, r[2]) for r in red["P"]] == [(False, "e1"), (True, "e2")]


def _whole(cfg, rows):
    """What a first read gives, with the grown logs' memory and extracts put back afterwards."""
    files = {p: p.read_bytes() for p in (
        readcache.cache_file(cfg, name, WT._EVIDENCE_VERSION, S.agentic_dir(cfg) / f"{name}.jsonl")
        for name in ("runner", "events"))}
    kept = dict(WT._PARSED)
    out = _afresh(cfg)
    WT._PARSED.clear()
    WT._PARSED.update(kept)
    for p, raw in files.items():
        p.write_bytes(raw)
    # the ticks a run of them hides move nothing: the plain fold of every row agrees
    downs = H.runner_downs(list(enumerate(rows)), [])
    assert sorted([(a, b) for a, b, part in out[0] if part == "restarting"] + out[1],
                  key=lambda d: d[0]) == [(a, b) for a, b, _, _ in downs]
    return out


def test_only_the_added_lines_are_parsed(cfg, monkeypatch):
    root = S.agentic_dir(cfg)
    _write(root / "runner.jsonl", ROWS)
    _write(root / "events.jsonl", RED)
    parsed = counted(monkeypatch, WT, "_journal_row")
    events = counted(monkeypatch, WT, "_event_row")
    _evidence(cfg)
    assert (len(parsed), len(events)) == (len(ROWS), len(RED))
    del parsed[:], events[:]
    first = WT.load_evidence(cfg, [])
    assert parsed == events == []
    _write(root / "runner.jsonl", _journal((20, "tick", {})), "a")
    again = WT.load_evidence(cfg, [])
    assert len(parsed) == 1 and events == []
    assert again.drains is first.drains and again.red is first.red  # equal: the same object


@pytest.mark.parametrize("change", ["shorter", "same-size", "replaced", "prefix"])
def test_a_rewritten_log_is_read_again(cfg, change):
    path = S.agentic_dir(cfg) / "events.jsonl"
    _write(path, RED)
    _evidence(cfg)
    if change == "shorter":
        _write(path, RED[:1])
    elif change == "same-size":
        text = path.read_text().replace('"e2"', '"e3"')
        path.write_text(text)
        os.utime(path, ns=(1, 1))
    elif change == "replaced":
        _write(path.with_name("new"), RED[3:] + RED)
        os.replace(path.with_name("new"), path)
    else:
        _write(path, RED[:1] + RED[3:] + RED)
    got = _evidence(cfg)
    assert got == _afresh(cfg) and got[3]


def test_a_partial_last_line_waits_and_a_broken_one_is_a_gap(cfg):
    path = S.agentic_dir(cfg) / "events.jsonl"
    line = json.dumps(RED[0])
    path.write_text("not json\n" + line[:20])
    (S.agentic_dir(cfg) / "runner.jsonl").write_text("")
    assert _evidence(cfg)[3:] == ({}, ["events.jsonl: line 1 unparsable"])
    with open(path, "a") as f:
        f.write(line[20:] + "\n")
    red, gaps = _evidence(cfg)[3:]
    assert red["P"][0][2] == "e1" and gaps == ["events.jsonl: line 1 unparsable"]


def test_missing_logs_are_gaps(cfg):
    assert _evidence(cfg)[4] == ["runner.jsonl: missing", "events.jsonl: missing"]
