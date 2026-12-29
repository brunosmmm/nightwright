"""SPEC-0880: a timeline of the system's state, apart from the work items."""
import datetime as dt
import json
import os
import subprocess
import threading

import pytest
from test_agentic_e2e import make_cfg, run_cli

from nightwright.agentic import events as EV
from nightwright.agentic import cli_scope as CS
from nightwright.agentic import data_usage as DU
from nightwright.agentic import gate_slots as GS
from nightwright.agentic import lease as L
from nightwright.agentic import machine_history as MH
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_jobs as RJ
from nightwright.agentic import resource_meter as RSM
from nightwright.agentic import schemas as SC
from nightwright.agentic import store as S
from nightwright.agentic import system_timeline as ST
from nightwright.agentic import usage_levels as UV
from nightwright.agentic import waits as WT
from nightwright.agentic import workers as WK

pytestmark = pytest.mark.fast

BASE = dt.datetime(2026, 12, 25, 12, 0).astimezone()
GIB = 1024 ** 3


def at(m):
    return BASE + dt.timedelta(minutes=m)


def ts(m):
    return at(m).isoformat(timespec="seconds")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agentic").mkdir(parents=True)
    # this host's disk, memory and lease are the test's
    monkeypatch.setattr(ST, "_disk", lambda path: (100 * GIB, 200 * GIB))
    monkeypatch.setattr(ST, "_memory", lambda: (50, 100))
    monkeypatch.setattr(EV, "temp_pressure", lambda cfg: None)
    monkeypatch.setattr(L, "is_held", lambda cfg: True)
    return {"data_dir": str(data), "cache_dir": str(tmp_path / "cache"), "agentic": {}}


def root(cfg):
    return S.agentic_dir(cfg)


def write_lines(path, rows, mode="a"):
    with open(path, mode, encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def jrow(m, kind, pid=1, **kw):
    return {"schema": "nw.runner.record.v1", "ts": ts(m), "kind": kind, "pid": pid, **kw}


def journal(cfg, *rows):
    write_lines(root(cfg) / "runner.jsonl", rows)


def event(cfg, m, type_, project="P", **data):
    write_lines(root(cfg) / "events.jsonl",
                [{"ts": ts(m), "type": type_, "project": project, "data": data}])


def limit(cfg, start, end=None, kind="weekly", model=None, id_="claude:weekly:x", cuts=()):
    write_lines(root(cfg) / "usage-limits.jsonl", [{
        "id": id_, "backend": "claude", "kind": kind, "model": model, "start": ts(start),
        "until": ts(start + 60), "end": None if end is None else ts(end),
        "cut_runs": [{"campaign": c, "run": "r"} for c in cuts]}])


def registry(cfg, *records):
    WK.path(cfg).parent.mkdir(parents=True, exist_ok=True)
    WK.path(cfg).write_text(json.dumps({"schema": WK.SCHEMA, "workers": list(records)}))


def worker(name="w1", **kw):
    return {"name": name, "ssh": "h", "slots": 2, **kw}


def records(cfg):
    found, _ = ST._records(cfg)
    return sorted(found.values(), key=lambda r: (r["start"], r["kind"], r["what"]))


def lines(cfg):
    try:
        return ST.log_path(cfg).read_text().splitlines()
    except FileNotFoundError:
        return []


def of(cfg, kind, **match):
    return [r for r in records(cfg)
            if r["kind"] == kind and all(r[k] == v for k, v in match.items())]


def spans(rows):
    return [(r["what"], r["start"], r["end"]) for r in rows]


def sample(cfg, m, occupied=1, slots=2):
    return ST.sync(cfg, sample={"occupied": occupied, "slots": slots}, now=at(m))


# ---- the journals -------------------------------------------------------------------------

def test_runner_periods_with_start_end_and_why(cfg):
    journal(cfg, jrow(0, "start"), jrow(5, "tick"), jrow(10, "draining", from_sha="a"),
            jrow(12, "stop", reason="code_changed"), jrow(13, "start", pid=2),
            jrow(20, "crash", pid=2, error="Boom: x"), jrow(25, "start", pid=3),
            jrow(30, "tick", pid=3), jrow(40, "start", pid=4))      # pid 3 died silently
    ST.sync(cfg, now=at(50))
    got = of(cfg, "runner")
    assert spans(got) == [
        ("up", ts(0), ts(10)), ("draining", ts(10), ts(12)), ("stopped", ts(12), ts(13)),
        ("up", ts(13), ts(20)), ("stopped", ts(20), ts(25)), ("up", ts(25), ts(30)),
        ("stopped", ts(30), ts(40)), ("up", ts(40), None)]
    assert [r["why"] for r in got] == [
        "started", "code changed", "code_changed", "started", "crash: Boom: x", "started",
        "silent restart", "started"]
    assert {r["source"] for r in got} == {"journal"} and {r["machine"] for r in got} == {"local"}
    assert {r["schema"] for r in got} == {"nw.system.v1"}


def test_runner_rows_out_of_the_usual_order(cfg):
    journal(cfg, jrow(1, "stop", reason="signal"), jrow(2, "crash", error="x"),
            jrow(3, "draining"), {"kind": "start"}, jrow(4, "start", pid=2))
    gaps = ST.sync(cfg, now=at(5))
    assert spans(of(cfg, "runner")) == [("stopped", ts(1), ts(4)), ("up", ts(4), None)]
    assert of(cfg, "runner")[0]["why"] == "signal"
    assert gaps == ["runner.jsonl: 1 rows with a malformed timestamp"]
    assert gaps[0] in ST.report(cfg, now=at(6))["gaps"]


def test_unreadable_journal_is_a_gap(cfg):
    (root(cfg) / "runner.jsonl").mkdir()
    event(cfg, 1, "red_main", episode=1, sha="a")
    gaps = ST.sync(cfg, now=at(2))
    assert len(gaps) == 1 and gaps[0].startswith("runner.jsonl: IsADirectoryError")
    assert of(cfg, "main")                              # the others are still read


def test_concurrent_updates_write_each_record_once(cfg):
    past(cfg)
    threads = [threading.Thread(target=ST.sync, args=(cfg,), kwargs={"now": at(20)})
               for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(lines(cfg)) == len(records(cfg)) > 0


def test_torn_last_line_of_the_log_is_not_glued_to(cfg):
    ST.log_path(cfg).write_text('{"id": "torn"')
    journal(cfg, jrow(0, "start"))
    ST.sync(cfg, now=at(1))
    assert spans(records(cfg)) == [("up", ts(0), None)]


def test_limit_period_follows_the_record(cfg):
    limit(cfg, 30, cuts=["c1"])
    ST.sync(cfg, now=at(31))
    [r] = of(cfg, "backend")
    assert (r["what"], r["start"], r["end"], r["backend"], r["why"], r["refs"]) == \
        ("limited", ts(30), None, "claude", "weekly limit", ["c1"])
    limit(cfg, 20)                              # an earlier cut moves the start back
    ST.sync(cfg, now=at(32))
    [r] = of(cfg, "backend")
    assert (r["id"], r["start"], r["end"]) == ("claude:weekly:x", ts(20), None)
    limit(cfg, 20, end=50)
    ST.sync(cfg, now=at(55))
    [r] = of(cfg, "backend")
    assert r["end"] == ts(50) and r["source"] == "usage_limits"


def test_model_limit_is_named_in_why(cfg):
    limit(cfg, 0, kind="model", model="opus", id_="claude:model:opus:x")
    ST.sync(cfg, now=at(1))
    assert of(cfg, "backend")[0]["why"] == "model limit (opus)"


def test_limit_file_is_read_only_when_it_changes(cfg, monkeypatch):
    from nightwright.agentic import usage_limits as UL
    limit(cfg, 0)
    ST.sync(cfg, now=at(1))
    monkeypatch.setattr(UL, "read_periods", lambda cfg: pytest.fail("read again"))
    ST.sync(cfg, now=at(2))


def test_red_main_episode_is_one_period_with_held(cfg):
    ST.sync(cfg, now=at(0))
    event(cfg, 1, "red_main", episode=1, sha="abcdef0123456789",
          merges=[{"campaign": "c1"}])
    event(cfg, 2, "red_main", episode=1, sha="abcdef0123456789")
    ST.sync(cfg, now=at(3))
    [r] = of(cfg, "main")
    assert (r["what"], r["start"], r["end"], r["project"], r["held"], r["refs"], r["why"]) == \
        ("failing", ts(1), None, "P", True, ["c1"], "red at abcdef012345")
    cfg["agentic"] = {"red_main": {"hold_merges": False}}
    event(cfg, 4, "red_main_cleared", episode=1)
    ST.sync(cfg, now=at(5))
    [r] = of(cfg, "main")
    assert r["end"] == ts(4) and r["held"] is True          # as first written


@pytest.mark.parametrize("setting,held", [(True, True), (False, False)])
def test_backfilled_episode_has_no_held_unless_still_open(cfg, setting, held):
    cfg["agentic"] = {"red_main": {"hold_merges": setting}}
    event(cfg, 1, "red_main", episode=1, sha="a")
    event(cfg, 2, "red_main_cleared", episode=1)
    event(cfg, 3, "red_main", episode=2, sha="b")
    ST.sync(cfg, now=at(4))
    assert [r["held"] for r in of(cfg, "main")] == [None, held]


def test_config_rows_are_settings_changes(cfg):
    journal(cfg, jrow(1, "config_reloaded", scope="user", changed=["a.b", "c"]),
            jrow(2, "config_load_failed", scope="project:P", error="ValueError: token=abc"),
            jrow(3, "config_reloaded", scope="project:P", changed=["gates"]))
    ST.sync(cfg, now=at(4))
    got = of(cfg, "settings")
    assert [(r["what"], r["scope"], r["project"], r["why"]) for r in got] == [
        ("changed", "user", None, "a.b, c"), ("invalid", "project:P", "P", "ValueError"),
        ("changed", "project:P", "P", "gates")]
    assert all(r["start"] == r["end"] for r in got)


# ---- backfill, idempotence, only what is new ----------------------------------------------

def past(cfg):
    journal(cfg, jrow(0, "start"), jrow(1, "worker_update_started", worker="w1"),
            jrow(2, "worker_update_busy", worker="w1"),
            jrow(3, "worker_update_started", worker="w1"),
            jrow(4, "worker_updated", worker="w1"),
            jrow(5, "worker_update_started", worker="w2"),
            jrow(6, "worker_update_failed", worker="w2"),
            jrow(7, "worker_update_started", worker="w3"),
            jrow(8, "worker_update_timeout", worker="w3"),
            jrow(9, "worker_update_started", worker="w4"),
            jrow(10, "stop", reason="signal"),
            jrow(11, "config_reloaded", scope="user", changed=["a"]))
    event(cfg, 2, "red_main", episode=1, sha="a")
    limit(cfg, 3, end=4)


def test_past_updating_periods(cfg):
    past(cfg)
    ST.sync(cfg, now=at(20))
    got = of(cfg, "machine", what="updating")
    assert [(r["machine"], r["start"], r["end"]) for r in got] == [
        ("w1", ts(1), ts(4)), ("w2", ts(5), ts(6)), ("w3", ts(7), ts(8)), ("w4", ts(9), ts(10))]
    assert {r["source"] for r in got} == {"journal"}


def test_sample_takes_over_an_open_past_updating_period(cfg):
    registry(cfg, worker(draining=True, update_pending={"since": ts(0)}))
    journal(cfg, jrow(0, "start"), jrow(1, "worker_update_started", worker="w1"))
    sample(cfg, 2)
    journal(cfg, jrow(3, "stop", reason="code_changed"), jrow(4, "start", pid=2),
            jrow(5, "worker_updated", pid=2, worker="w1"))
    sample(cfg, 6)
    assert spans(of(cfg, "machine")) == [("updating", ts(1), None)]
    registry(cfg, worker())
    sample(cfg, 7)
    assert spans(of(cfg, "machine")) == [("updating", ts(1), ts(7)), ("up", ts(7), None)]


def test_first_update_is_the_first_sync_even_without_events(cfg):
    ST.sync(cfg, now=at(0))
    event(cfg, 1, "red_main", episode=1, sha="a")
    event(cfg, 2, "red_main_cleared", episode=1)
    ST.sync(cfg, now=at(3))
    assert of(cfg, "main")[0]["held"] is True


def test_second_update_and_reread_add_nothing(cfg):
    past(cfg)
    ST.sync(cfg, now=at(20))
    first = lines(cfg)
    assert {r["kind"] for r in records(cfg)} == {"runner", "machine", "settings", "main",
                                                  "backend"}
    ST.sync(cfg, now=at(21))
    assert lines(cfg) == first
    ST.state_path(cfg).unlink()                     # from offset 0 again
    ST.sync(cfg, now=at(22))
    assert lines(cfg) == first


def test_later_update_parses_only_new_journal_lines(cfg, monkeypatch):
    past(cfg)
    ST.sync(cfg, now=at(20))
    seen = []
    real = ST._journal_row
    monkeypatch.setattr(ST, "_journal_row",
                        lambda *a: (seen.append(a[-1]["kind"]), real(*a))[1])
    journal(cfg, jrow(30, "start", pid=2))
    ST.sync(cfg, now=at(31))
    assert seen == ["start"]
    assert of(cfg, "runner")[-1]["start"] == ts(30)
    assert of(cfg, "runner", what="stopped")[0]["end"] == ts(30)


def test_half_written_and_unparsable_lines(cfg):
    journal(cfg, jrow(0, "start"))
    with open(root(cfg) / "runner.jsonl", "a") as f:
        f.write("garbage\n" + json.dumps(jrow(5, "stop", reason="signal")))     # no newline yet
    gaps = ST.sync(cfg, now=at(6))
    assert gaps == ["runner.jsonl: line 2 unparsable"]
    assert spans(of(cfg, "runner")) == [("up", ts(0), None)]


def test_no_files_gives_nothing(cfg):
    assert ST.sync(cfg, now=at(0)) == []
    assert lines(cfg) == [] and records(cfg) == []


# ---- sampling ------------------------------------------------------------------------------

def test_machine_states(cfg):
    registry(cfg, worker("up"), worker("off", enabled=False), worker("drain", draining=True),
             worker("upd", draining=True, update_pending={"since": ts(0)}),
             worker("cool", cooldown_until=ts(10)), worker("cooled", cooldown_until=ts(-10)))
    sample(cfg, 0)
    assert {r["machine"]: r["what"] for r in of(cfg, "machine")} == {
        "up": "up", "off": "off", "drain": "draining", "upd": "updating", "cool": "down",
        "cooled": "up"}
    sample(cfg, 11)                                 # the cooldown has passed
    assert spans(of(cfg, "machine", machine="cool")) == [("down", ts(0), ts(11)),
                                                          ("up", ts(11), None)]


def test_slot_records(cfg, monkeypatch):
    registry(cfg, worker("w1"), worker("off", enabled=False))
    monkeypatch.setattr(RJ, "live", lambda cfg, campaign=None: [{"worker": "w1"}] * 2)
    monkeypatch.setattr(GS, "held", lambda cfg, pool: [{"slot": 0}])
    sample(cfg, 0, occupied=1, slots=2)
    got = {(r["pool"], r["machine"]): (r["what"], r["in_use"], r["limit"])
           for r in of(cfg, "slots")}
    assert got == {("campaign", "local"): ("free", 1, 2), ("gate", "local"): ("free", 1, 2),
                   ("gate", "w1"): ("full", 2, 2)}
    sample(cfg, 1, occupied=2, slots=2)             # full exactly at the limit
    sample(cfg, 2, occupied=2, slots=3)             # the limit changed
    assert [(r["what"], r["in_use"], r["limit"], r["end"])
            for r in of(cfg, "slots", pool="campaign")] == [
        ("free", 1, 2, ts(1)), ("full", 2, 2, ts(2)), ("free", 2, 3, None)]


def test_tick_without_counts_samples_no_campaign_slots(cfg):
    ST.sync(cfg, sample={"occupied": None, "slots": None}, now=at(0))
    assert of(cfg, "slots", pool="campaign") == []
    assert of(cfg, "slots", pool="gate")


def test_unchanged_sample_appends_nothing_and_30_second_limit(cfg):
    sample(cfg, 0)
    first = lines(cfg)
    sample(cfg, 1)
    assert lines(cfg) == first
    ST.sync(cfg, sample={"occupied": 2, "slots": 2},
            now=at(1) + dt.timedelta(seconds=29))
    assert lines(cfg) == first
    ST.sync(cfg, sample={"occupied": 2, "slots": 2},
            now=at(1) + dt.timedelta(seconds=30))
    assert of(cfg, "slots", pool="campaign", what="full")


def test_sync_without_a_sample_samples_nothing(cfg):
    ST.sync(cfg, now=at(0))
    assert records(cfg) == []


@pytest.mark.parametrize("readings,state", [
    ([(5 * GIB - 1, 40 * GIB)], "open"),        # under 5 GiB
    ([(5 * GIB, 40 * GIB)], "none"),
    ([(9 * GIB, 200 * GIB)], "open"),           # under 5 percent
    ([(10 * GIB, 200 * GIB)], "none"),
    ([(5 * GIB - 1, 20 * GIB)], "open"),        # SPEC-0909: the smallest size the limit is for
    ([(5 * GIB - 1, 20 * GIB - 1)], "none"),    # a smaller drive is judged by share alone
    ([(int(3.4 * GIB), int(7.7 * GIB))], "none"),
    ([(8 * GIB // 20 - 1, 8 * GIB)], "open"),   # under 5 percent, small
    ([(8 * GIB // 20 + 1, 8 * GIB)], "none"),
    ([(5 * GIB - 1, None)], "open"),            # unknown size: judged by size
    ([(5 * GIB, None)], "none"),
])
def test_low_disk_thresholds(cfg, monkeypatch, readings, state):
    monkeypatch.setattr(ST, "_disk", lambda path: readings[0])
    sample(cfg, 0)
    assert len(of(cfg, "resource", what="low_disk")) == (state == "open")


def test_low_disk_and_memory_hysteresis(cfg, monkeypatch):
    free, memory = [4 * GIB], [(9, 100)]
    monkeypatch.setattr(ST, "_disk", lambda path: (free[0], 40 * GIB))
    monkeypatch.setattr(ST, "_memory", lambda: memory[0])
    sample(cfg, 0)
    free[0], memory[0] = 6 * GIB, (12, 100)      # above the threshold, not 25 percent above
    sample(cfg, 1)
    assert [r["end"] for r in of(cfg, "resource")] == [None, None]
    free[0], memory[0] = int(6.25 * GIB), (13, 100)
    sample(cfg, 2)
    got = of(cfg, "resource")
    assert [(r["what"], r["machine"], r["start"], r["end"]) for r in got] == [
        ("low_disk", "local", ts(0), ts(2)), ("low_memory", "local", ts(0), ts(2))]
    assert [r["why"] for r in got] == ["4.0 GiB free (10%)", "9% available"]


@pytest.mark.parametrize("total,at_5_5,at_6_25", [
    (10 * GIB, None, ts(2)),                    # small: the share alone ends it
    (100 * GIB, None, ts(2)),                   # large: 6.25 percent is also 6.25 GiB here
])
def test_low_disk_ends_25_percent_above_each_limit(cfg, monkeypatch, total, at_5_5, at_6_25):
    free = [total * 4 // 100]
    monkeypatch.setattr(ST, "_disk", lambda path: (free[0], total))
    sample(cfg, 0)
    free[0] = total * 55 // 1000                 # above 5 percent, not 25 percent above
    sample(cfg, 1)
    assert [r["end"] for r in of(cfg, "resource")] == [at_5_5]
    free[0] = total * 625 // 10000
    sample(cfg, 2)
    assert [r["end"] for r in of(cfg, "resource")] == [at_6_25]


def test_a_large_drive_stays_low_under_the_size_end_limit(cfg, monkeypatch):
    free = [4 * GIB]
    monkeypatch.setattr(ST, "_disk", lambda path: (free[0], 20 * GIB))
    sample(cfg, 0)
    free[0] = 6 * GIB                            # 30 percent free, under 6.25 GiB
    sample(cfg, 1)
    assert [r["end"] for r in of(cfg, "resource")] == [None]


def test_the_temporary_folder_is_not_low_disk(cfg, monkeypatch):
    disks = {cfg["data_dir"]: (100 * GIB, 200 * GIB),
             "/tmpx": (int(3.4 * GIB), int(7.7 * GIB))}
    monkeypatch.setenv("TMPDIR", "/tmpx")
    monkeypatch.setattr(ST, "_disk", lambda path: disks[path])
    sample(cfg, 0)
    assert of(cfg, "resource", what="low_disk") == []
    disks["/tmpx"] = (GIB, 200 * GIB)            # low by size and share, still not this limit
    sample(cfg, 1)
    assert of(cfg, "resource", what="low_disk") == []


def test_an_open_low_disk_period_ends_with_the_temporary_folder_still_low(cfg, monkeypatch):
    ST._append(cfg, [ST._record("resource", "low_disk", ts(0), subject=("local",),
                                source="sample", machine="local", why="3.4 GiB free (44%)")])
    disks = {cfg["data_dir"]: (100 * GIB, 200 * GIB),
             "/tmpx": (int(3.4 * GIB), int(7.7 * GIB))}
    monkeypatch.setenv("TMPDIR", "/tmpx")
    monkeypatch.setattr(ST, "_disk", lambda path: disks[path])
    sample(cfg, 1)
    assert [r["end"] for r in of(cfg, "resource", what="low_disk")] == [ts(1)]


def test_an_unreadable_data_drive_changes_nothing(cfg, monkeypatch):
    disk = [(GIB, 200 * GIB)]
    monkeypatch.setattr(ST, "_disk", lambda path: disk[0])
    sample(cfg, 0)
    disk[0] = None                               # unreadable: stays open
    monkeypatch.setattr(ST, "_memory", lambda: None)
    sample(cfg, 1)
    assert [r["end"] for r in of(cfg, "resource")] == [None]


def test_real_disk_and_memory_readers(tmp_path):
    free, total = ST._disk(str(tmp_path))
    assert 0 <= free <= total
    assert ST._disk(str(tmp_path / "missing")) is None
    memory = ST._memory()
    assert memory is None or 0 <= memory[0] <= memory[1]


def test_worker_low_disk_and_memory(cfg):
    info = {"free_bytes": GIB, "capacity": {"mem_total_mb": 100, "mem_available_mb": 5}}
    registry(cfg, worker(info=info, info_at=ts(0)))
    sample(cfg, 1)
    assert [(r["what"], r["machine"], r["end"]) for r in of(cfg, "resource")] == [
        ("low_disk", "w1", None), ("low_memory", "w1", None)]
    registry(cfg, worker(info={"free_bytes": 100 * GIB,
                               "capacity": {"mem_total_mb": 100, "mem_available_mb": 50}},
                         info_at=ts(2)))
    sample(cfg, 3)
    assert [r["end"] for r in of(cfg, "resource")] == [ts(3), ts(3)]


@pytest.mark.parametrize("info,opens", [
    ({"free_bytes": int(3.4 * GIB), "total_bytes": int(7.7 * GIB)}, False),   # small drive
    ({"free_bytes": int(3.4 * GIB)}, True),                  # an older `nw`: judged by size
    ({"free_bytes": int(3.4 * GIB), "total_bytes": "big"}, True),
    ({"free_bytes": int(3.4 * GIB), "total_bytes": 100 * GIB}, True),
    ({"free_bytes": GIB // 4, "total_bytes": int(7.7 * GIB)}, True),          # under 5 percent
    ({"total_bytes": int(7.7 * GIB)}, False),                # no free space reported
])
def test_worker_drive_is_judged_by_its_size(cfg, info, opens):
    registry(cfg, worker(info=info, info_at=ts(0)))
    sample(cfg, 1)
    assert len(of(cfg, "resource", what="low_disk")) == opens


def test_a_worker_period_ends_when_its_small_drives_size_is_reported(cfg):
    info = {"free_bytes": int(3.4 * GIB)}
    registry(cfg, worker(info=info, info_at=ts(0)))
    sample(cfg, 1)
    registry(cfg, worker(info={**info, "total_bytes": int(7.7 * GIB)}, info_at=ts(2)))
    sample(cfg, 3)
    assert [r["end"] for r in of(cfg, "resource", what="low_disk")] == [ts(3)]


def test_stale_worker_info_opens_nothing_and_ends_an_open_period(cfg):
    info = {"free_bytes": GIB}
    registry(cfg, worker(info=info, info_at=ts(0)))
    sample(cfg, 16)                                             # already stale
    assert of(cfg, "resource") == []
    registry(cfg, worker(info=info, info_at=ts(20)))
    sample(cfg, 21)
    sample(cfg, 35)                                             # 15 minutes: still fresh
    assert [r["end"] for r in of(cfg, "resource")] == [None]
    sample(cfg, 50)
    assert [(r["start"], r["end"]) for r in of(cfg, "resource")] == [(ts(21), ts(35))]


def test_unreadable_registry_and_removed_worker(cfg):
    registry(cfg, worker(info={"free_bytes": GIB}, info_at=ts(0)))
    sample(cfg, 1)
    WK.path(cfg).write_text("{not json")
    sample(cfg, 2)
    assert of(cfg, "machine")[0]["end"] is None
    registry(cfg)
    sample(cfg, 3)
    assert {r["end"] for r in records(cfg) if r["machine"] == "w1"} == {ts(3)}
    assert [r["end"] for r in of(cfg, "slots", machine="local", pool="gate")] == [None]


def test_unreadable_memory_and_gate_slots(cfg, monkeypatch):
    from nightwright.agentic import worker_capacity as WC
    monkeypatch.undo()                                  # the real `_memory`
    monkeypatch.setattr(ST, "_disk", lambda path: (100 * GIB, 200 * GIB))
    monkeypatch.setattr(WC, "_meminfo", lambda root: (None, None))
    assert ST._memory() is None

    def boom(cfg, pool):
        raise OSError("locks")

    monkeypatch.setattr(GS, "held", boom)
    sample(cfg, 0)
    assert of(cfg, "slots", pool="gate") == [] and of(cfg, "resource") == []
    assert of(cfg, "slots", pool="campaign")            # the rest is still sampled


def test_a_sample_starts_no_subprocess(cfg, monkeypatch):
    registry(cfg, worker(info={"free_bytes": GIB}, info_at=ts(0)))

    def forbidden(*a, **kw):
        raise AssertionError(f"subprocess: {a}")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    monkeypatch.setattr(os, "posix_spawn", forbidden)
    sample(cfg, 1)
    assert of(cfg, "machine") and of(cfg, "resource")


# ---- the runner stops ----------------------------------------------------------------------

def sampled_open(cfg):
    return [r for r in records(cfg) if r["source"] == "sample" and r["end"] is None]


@pytest.mark.parametrize("row", [jrow(5, "stop", reason="signal"), jrow(5, "crash", error="x")])
def test_runner_stop_ends_sampled_periods(cfg, row):
    registry(cfg, worker())
    journal(cfg, jrow(0, "start"))
    sample(cfg, 1)
    assert sampled_open(cfg)
    journal(cfg, row)
    ST.sync(cfg, now=at(6))
    assert not sampled_open(cfg)
    assert {r["end"] for r in records(cfg) if r["source"] == "sample"} == {ts(5)}


def test_silent_restart_ends_sampled_periods(cfg):
    journal(cfg, jrow(0, "start"), jrow(2, "tick"))
    sample(cfg, 1)
    journal(cfg, jrow(10, "start", pid=2))
    ST.sync(cfg, now=at(11))
    assert {r["end"] for r in records(cfg) if r["source"] == "sample"} == {ts(2)}


def test_silent_restart_of_an_idle_runner_starts_at_its_last_sample(cfg, monkeypatch):
    journal(cfg, jrow(0, "start"), jrow(2, "tick"))     # then idle: samples, no journal rows
    sample(cfg, 3)
    monkeypatch.setattr(ST, "_memory", lambda: (5, 100))
    sample(cfg, 180)
    sample(cfg, 240)
    journal(cfg, jrow(300, "start", pid=2))
    sample(cfg, 301)
    assert spans(of(cfg, "resource")) == [("low_memory", ts(180), ts(240)),
                                          ("low_memory", ts(301), None)]
    assert spans(of(cfg, "runner")) == [
        ("up", ts(0), ts(240)), ("stopped", ts(240), ts(300)), ("up", ts(300), None)]
    before = lines(cfg)                                 # `sampled_at` is now pid 2's
    state = json.loads(ST.state_path(cfg).read_text())
    del state["journal"]                                # the journal from offset 0 again
    ST.state_path(cfg).write_text(json.dumps(state))
    ST.sync(cfg, now=at(302))
    assert lines(cfg) == before


def test_restart_for_new_code_ends_no_sampled_period(cfg):
    journal(cfg, jrow(0, "start"))
    sample(cfg, 1)
    before = len(sampled_open(cfg))
    journal(cfg, jrow(5, "stop", reason="code_changed"), jrow(6, "start", pid=2))
    sample(cfg, 7)
    assert len(sampled_open(cfg)) == before


@pytest.mark.parametrize("plan,ended", [
    ({"started_at": ts(3), "phase": "done", "stop": {"pid": 1}}, False),
    ({"started_at": ts(3), "phase": "stop"}, False),            # the stop is still running
    ({"started_at": ts(3), "phase": "done", "stop": {"pid": 9}}, True),
    ({"started_at": ts(8), "phase": "done", "stop": {"pid": 1}}, True),     # a later restart
    ({"started_at": ts(3), "phase": "stop", "error": "stop: no"}, True),
])
def test_nw_queue_restart_ends_no_sampled_period(cfg, plan, ended):
    journal(cfg, jrow(0, "start"))
    sample(cfg, 1)
    (root(cfg) / "restart.json").write_text(json.dumps(plan))
    journal(cfg, jrow(5, "stop", reason="signal"))
    ST.sync(cfg, now=at(6))
    assert (not sampled_open(cfg)) is ended


@pytest.mark.parametrize("row,plan,planned", [
    (jrow(5, "stop", reason="signal"), {"started_at": ts(3), "phase": "done", "stop": {"pid": 1}},
     True),
    (jrow(5, "stop", reason="code_changed"), None, True),
    (jrow(5, "stop", reason="signal"), None, False),
    (jrow(5, "crash", error="x"), {"started_at": ts(3), "phase": "stop"}, False),
])
def test_a_stop_of_a_planned_restart_is_marked(cfg, row, plan, planned):
    """SPEC-0976 AC7, AC9: `what` and `why` read as before."""
    if plan:
        (root(cfg) / "restart.json").write_text(json.dumps(plan))
    journal(cfg, jrow(0, "start"), row, jrow(8, "start", pid=2))
    ST.sync(cfg, now=at(9))
    found, _ = ST.periods(cfg, now=at(9))
    rec, = [r for r in found if r["kind"] == "runner" and r["what"] == "stopped"]
    why = row.get("reason") or f"crash: {row['error']}"
    assert (rec["what"], rec["why"], rec["end"]) == ("stopped", why, ts(8))
    assert rec.get("planned", False) is planned
    assert not [r for r in found if r is not rec and r.get("planned")]


def test_dead_runner_shows_as_stopped_when_read(cfg, monkeypatch):
    journal(cfg, jrow(0, "start"), jrow(2, "tick"))
    sample(cfg, 5)
    monkeypatch.setattr(L, "is_held", lambda cfg: False)
    before = lines(cfg)
    doc = ST.report(cfg, since=at(0), now=at(60))
    got = {(p["kind"], p["what"]): (p["start"], p["end"]) for p in doc["periods"]}
    assert got[("runner", "up")] == (ts(0), ts(5))             # the sample is later
    assert got[("runner", "stopped")] == (ts(5), None)
    assert got[("slots", "free")] == (ts(5), ts(5))
    assert lines(cfg) == before                                 # at read time only


def test_stopped_runner_is_not_doubled_when_read(cfg, monkeypatch):
    journal(cfg, jrow(0, "start"), jrow(2, "stop", reason="signal"))
    ST.sync(cfg, now=at(3))
    monkeypatch.setattr(L, "is_held", lambda cfg: False)
    doc = ST.report(cfg, since=at(0), now=at(60))
    assert [p["what"] for p in doc["periods"]] == ["up", "stopped"]


# ---- bounds ---------------------------------------------------------------------------------

def old(i, kind, what, start, end):
    return ST._record(kind, what, ts(start), source="sample", id=f"r{i}",
                      end=None if end is None else ts(end))


def test_compaction(cfg, monkeypatch):
    day = 24 * 60
    rows = [old(0, "machine", "down", -200 * day, None),             # open: always kept
            old(1, "machine", "down", -200 * day, -91 * day),        # too old
            old(2, "slots", "full", -30, -20), old(3, "slots", "full", -20, -10),
            old(4, "machine", "up", -60, -50), old(5, "machine", "up", -50, -5),
            old(6, "machine", "up", -50, -5)]
    ST._append(cfg, rows + [rows[0]])
    sizes = [len(json.dumps(r)) + 1 for r in rows]
    four = sizes[0] + sum(sizes[4:])
    monkeypatch.setattr(ST, "MAX_BYTES", four)
    monkeypatch.setattr(ST, "TARGET_BYTES", four)
    state = {}
    ST._compact(cfg, state, BASE)
    # the old one goes, then both slots records are older in line than any other
    assert [json.loads(x)["id"] for x in lines(cfg)] == ["r0", "r4", "r5", "r6"]
    assert dt.datetime.fromisoformat(state["floor"]) == BASE - dt.timedelta(days=90)
    monkeypatch.setattr(ST, "MAX_BYTES", sizes[0])
    monkeypatch.setattr(ST, "TARGET_BYTES", sizes[0])
    ST._compact(cfg, state, BASE)
    assert [json.loads(x)["id"] for x in lines(cfg)] == ["r0"]
    assert state["floor"] == ts(-5)


def test_small_log_is_left_alone(cfg):
    ST._append(cfg, [old(1, "machine", "down", -200 * 24 * 60, -100 * 24 * 60)] * 2)
    ST._compact(cfg, {}, BASE)
    assert len(lines(cfg)) == 2


def test_records_below_the_floor_are_not_filled_in_again(cfg):
    journal(cfg, jrow(0, "config_reloaded", scope="user", changed=["a"]),
            jrow(10, "config_reloaded", scope="user", changed=["b"]))
    ST.state_path(cfg).write_text(json.dumps({"floor": ts(5)}))
    ST.sync(cfg, now=at(20))
    assert [r["why"] for r in of(cfg, "settings")] == ["b"]


def test_sync_compacts_an_oversized_log(cfg, monkeypatch):
    monkeypatch.setattr(ST, "MAX_BYTES", 1)
    monkeypatch.setattr(ST, "TARGET_BYTES", 1)
    journal(cfg, jrow(0, "start"), jrow(1, "config_reloaded", scope="user", changed=["a"]))
    ST.sync(cfg, now=at(2))
    assert spans(records(cfg)) == [("up", ts(0), None)]


def test_reader_parses_only_new_lines(cfg, monkeypatch):
    ST._append(cfg, [old(1, "machine", "up", 0, None)])
    ST.report(cfg, now=at(10))
    ST._LOG.clear()                                 # another process: the fold on disk
    seen = []
    real = ST._log_row
    monkeypatch.setattr(ST, "_log_row", lambda d, r: (seen.append(r["id"]), real(d, r))[1])
    ST._append(cfg, [old(2, "machine", "up", 1, None)])
    ST.report(cfg, now=at(10))
    assert seen == ["r2"]


def test_command_order_parses_only_new_lines_in_the_next_process(cfg, monkeypatch):
    seen = []
    real = ST._log_row
    monkeypatch.setattr(ST, "_log_row", lambda d, r: (seen.append(r["id"]), real(d, r))[1])

    def command():                                      # `sync` then `report`, one process
        ST._LOG.clear()
        seen.clear()
        ST.sync(cfg, now=at(10))
        ST.report(cfg, now=at(10))

    ST._append(cfg, [old(1, "machine", "up", 0, None)])
    command()                                           # this `sync` appends nothing
    assert seen == ["r1"]
    ST._append(cfg, [old(2, "machine", "up", 1, None)])
    command()
    assert seen == ["r2"]
    journal(cfg, jrow(2, "config_reloaded", scope="user", changed=["a"]))
    command()                                           # this one appends
    assert seen == [f"settings:changed:user:{ts(2)}"]
    command()
    assert seen == []


def test_data_usage_counts_the_timeline_files(cfg):
    sample(cfg, 0)
    row = next(r for r in DU.usage(cfg)["sources"] if r["id"] == "system-timeline")
    assert row["files"] == 4 and row["retention"]["rule"] == "size"    # SPEC-0884: the samples


# ---- the report ------------------------------------------------------------------------------

def campaign(cfg, cid, project, *waits, state="IMPLEMENTING"):
    """A campaign created at minute 0 whose ledger says why it waited: `(minute, cause,
    detail)`, the last one until it ends at minute 60."""
    d = S.campaign_dir(cfg, cid)
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps({
        "schema": "nw.campaign.v1", "id": cid, "project": project, "state": "MERGED",
        "created_at": ts(0), "updated_at": ts(60)}))
    write_lines(d / "ledger.jsonl", [
        *({"ts": ts(m), "type": "wait", "cause": c, "detail": x} for m, c, x in waits),
        {"ts": ts(60), "type": "transition", "from": state, "to": "MERGED", "reason": "x"}])


def periods_of(doc):
    return {(p["kind"], p["what"], p["pool"] or p["machine"] or p["project"]): p
            for p in doc["periods"]}


def test_report_joins_waiting_and_cost(cfg, monkeypatch):
    campaign(cfg, "c1", "P", (0, "usage_limit", "claude"), (10, "runner_restart", "draining"),
             (20, "merge_held", "red_base"), (30, "campaign_slot", None),
             (40, "gate_slot", None), (50, "other", "temp_pressure"))
    campaign(cfg, "c2", "Q", (0, "merge_held", "red_base"), (30, "usage_limit", "cursor"),
             (40, "other", "runner_not_running"))
    mk = ST._record
    ST._append(cfg, [
        mk("backend", "limited", ts(0), source="usage_limits", id="l", backend="claude",
           why="weekly limit", end=ts(60)),
        mk("backend", "limited", ts(0), source="usage_limits", id="m", backend="claude",
           why="model limit (opus)", end=ts(60), project="model"),
        mk("runner", "stopped", ts(0), source="journal", end=ts(60), machine="local"),
        mk("runner", "draining", ts(0), source="journal", end=ts(60), machine="local"),
        mk("runner", "up", ts(0), source="journal", end=ts(60), machine="up-runner"),
        mk("main", "failing", ts(0), source="events", project="P", end=ts(60)),
        mk("slots", "full", ts(0), source="sample", pool="campaign", machine="local",
           end=ts(60)),
        mk("slots", "full", ts(0), source="sample", pool="gate", machine="local", end=ts(60),
           subject=("gate",)),
        mk("machine", "down", ts(0), source="sample", machine="w1", end=ts(60)),
        mk("resource", "low_temp", ts(0), source="sample", machine="local", end=ts(60)),
        mk("resource", "low_disk", ts(0), source="sample", machine="local", end=ts(60)),
        mk("resource", "low_disk", ts(1), source="sample", machine="w1", end=ts(60)),
        mk("settings", "changed", ts(5), source="journal", end=ts(5), scope="user"),
        mk("runner", "up", ts(-100), source="journal", end=ts(-90), machine="before"),
    ])
    doc = ST.report(cfg, since=at(0), until=at(60), now=at(90),
                    scope=CS.Scope(project=None))
    got = periods_of(doc)
    total = 2.0                                             # two campaigns, an hour each

    def cost(*key):
        assert got[key]["waiting_h"] == total, key
        return got[key]["cost_h"]

    ten = round(10 / 60, 3)
    assert got[("backend", "limited", "model")]["cost_h"] is None
    assert [p["cost_h"] for p in doc["periods"] if p["id"] == "l"] == [ten]
    assert cost("runner", "stopped", "local") == round(30 / 60, 3)     # c1 10, c2 20
    assert cost("runner", "draining", "local") == round(30 / 60, 3)    # the same waits
    assert cost("runner", "up", "up-runner") is None
    assert cost("main", "failing", "P") == ten                         # not Q's
    assert cost("slots", "full", "campaign") == ten
    assert cost("slots", "full", "gate") == ten
    assert cost("machine", "down", "w1") == ten
    low = {p["what"]: p["cost_h"] for p in doc["periods"]
           if p["kind"] == "resource" and p["machine"] == "local"}
    assert low == {"low_temp": ten, "low_disk": None}       # SPEC-0887: temp waits join low_temp
    assert doc["causes"]["temp_space"] == ten
    assert got[("resource", "low_disk", "w1")]["cost_h"] is None
    change = got[("settings", "changed", None)]
    assert (change["waiting_h"], change["cost_h"]) == (0.0, None)
    assert ("runner", "up", "before") not in got
    assert sum(doc["causes"].values()) == pytest.approx(total, abs=0.01)
    assert doc["causes"]["merge_held"] == round(40 / 60, 3)
    assert {i["campaign"] for i in doc["items"]} == {"c1", "c2"} and doc["note"] is None
    only = ST.report(cfg, since=at(0), until=at(60), now=at(90), scope=CS.Scope(project="Q"))
    assert {(i["campaign"], i["project"]) for i in only["items"]} == {("c2", "Q")}
    assert only["causes"] == doc["causes"]
    none = ST.report(cfg, since=at(0), until=at(60), now=at(90))
    assert none["items"] == [] and none["note"] == ST.NO_SCOPE
    clipped = ST.report(cfg, since=at(30), until=at(40), now=at(90))
    assert periods_of(clipped)[("slots", "full", "campaign")]["waiting_h"] == round(20 / 60, 3)


def test_report_default_window_is_24_hours(cfg):
    ST._append(cfg, [old(1, "machine", "up", -30 * 60, -25 * 60),
                     old(2, "machine", "up", -30 * 60, -23 * 60)])
    doc = ST.report(cfg, now=BASE)
    assert [p["id"] for p in doc["periods"]] == ["r2"] and doc["since"] == ts(-24 * 60)


def test_window_segments_clips_and_reports_a_broken_campaign(cfg):
    campaign(cfg, "c1", None, (0, "campaign_slot", None))
    campaign(cfg, "c2", "P", (0, "campaign_slot", None))
    ledger = S.campaign_dir(cfg, "c2") / "ledger.jsonl"
    ledger.unlink()
    ledger.mkdir()                                      # unreadable
    rows, gaps = WT.window_segments(cfg, since=at(10), until=at(20), now=at(90))
    [row] = [r for r in rows if r["campaign"] == "c1"]
    assert row["project"] == S.INTERNAL_PROJECT
    assert [(s["start"], s["end"]) for s in row["segments"]] == [(at(10), at(20))]
    assert [r["campaign"] for r in rows] == ["c1"]
    assert any(g.startswith("c2: IsADirectoryError") for g in gaps), gaps
    assert WT.window_segments(cfg, since=at(61), now=at(90))[0] == []


# ---- the command ----------------------------------------------------------------------------

@pytest.fixture
def cli_cfg(tmp_path, monkeypatch, code_repo):
    cfg = make_cfg(tmp_path, code_repo.root, tmp_path / "script.json")
    cfg["cache_dir"] = str(tmp_path / "cache")
    root(cfg).mkdir(parents=True)
    campaign(cfg, "c1", "Meta-Tools", (0, "campaign_slot", None))
    campaign(cfg, "c2", "Other", (0, "campaign_slot", None))
    journal(cfg, jrow(0, "start"), jrow(10, "stop", reason="signal"))
    for key in (*CS.AGENT_VARS, "NW_MAILBOX_ADDR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(L, "is_held", lambda cfg: True)
    return cfg


def timeline(cfg, monkeypatch, *args, project="Meta-Tools"):
    monkeypatch.setattr(CS, "repo_project",
                        lambda cwd, c=None: (cfg, project) if project else None)
    window = ["--since", ts(0), "--until", ts(60)]
    return run_cli(cfg, monkeypatch, ["system", "timeline", *window, *args])


def doc_of(result):
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def campaigns(doc):
    return {i["campaign"] for i in doc["items"]}


def test_command_json_and_project_scope(cli_cfg, monkeypatch):
    doc = doc_of(timeline(cli_cfg, monkeypatch, "--json"))
    assert doc["schema"] == "nw.system.timeline.v1"
    assert campaigns(doc) == {"c1"} and doc["note"] is None
    assert [p["what"] for p in doc["periods"]] == ["up", "stopped"]      # synced first
    assert campaigns(doc_of(timeline(cli_cfg, monkeypatch, "--json", "--all-projects"))) == \
        {"c1", "c2"}
    assert campaigns(doc_of(timeline(cli_cfg, monkeypatch, "--json", project=None))) == \
        {"c1", "c2"}
    assert campaigns(doc_of(timeline(cli_cfg, monkeypatch, "--json", "--project", "Meta-Tools",
                                     project=None))) == {"c1"}


def test_command_agent_scope_and_refusals(cli_cfg, monkeypatch):
    monkeypatch.setenv("NW_CAMPAIGN", "c1")
    doc = doc_of(timeline(cli_cfg, monkeypatch, "--json", project=None))
    assert doc["items"] == [] and "no registered project" in doc["note"]
    assert doc["periods"] and doc["causes"]
    r = timeline(cli_cfg, monkeypatch, "--all-projects")
    assert r.exit_code != 0 and "cannot read every project" in r.output
    r = timeline(cli_cfg, monkeypatch, "--project", "nope")
    assert r.exit_code != 0 and "unknown project" in r.output
    r = timeline(cli_cfg, monkeypatch, "--project", "Meta-Tools", "--all-projects")
    assert r.exit_code != 0 and "exclusive" in r.output
    monkeypatch.setenv("NW_MAILBOX_ADDR", "conductor")
    assert campaigns(doc_of(timeline(cli_cfg, monkeypatch, "--json", "--all-projects"))) == \
        {"c1", "c2"}


def test_command_text_and_bad_time(cli_cfg, monkeypatch):
    r = timeline(cli_cfg, monkeypatch)
    assert r.exit_code == 0, r.output
    assert "runner stopped" in r.output and "signal" in r.output and "cost" in r.output
    assert "runner up" not in r.output
    assert "no free campaign slot" in r.output
    assert "  c1  Meta-Tools" in r.output and "  c2  Other" not in r.output
    r = run_cli(cli_cfg, monkeypatch, ["system", "timeline", "--since", "yesterdayish"])
    assert r.exit_code != 0 and "not a date" in r.output


def test_command_shows_the_log_when_the_update_fails(cli_cfg, monkeypatch):
    def boom(*a, **kw):
        raise OSError("disk")

    ST._append(cli_cfg, [old(1, "machine", "down", 1, 2)])
    monkeypatch.setattr(ST, "sync", boom)
    doc = doc_of(timeline(cli_cfg, monkeypatch, "--json"))
    assert [p["id"] for p in doc["periods"]] == ["r1"]
    assert "update failed: OSError: disk" in doc["gaps"]


# ---- the runner ------------------------------------------------------------------------------

def test_runner_updates_after_each_tick(cli_cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(ST, "sync", lambda cfg, sample=None: calls.append(sample))
    Q.run(cli_cfg, max_ticks=2, poll_interval_s=0.01)
    assert len(calls) == 2
    assert all(c["occupied"] == 0 and c["slots"] >= 1 for c in calls), calls


def test_failing_update_does_not_fail_the_tick(cli_cfg, monkeypatch):
    def boom(cfg, sample=None):
        raise ValueError("broken")

    monkeypatch.setattr(ST, "sync", boom)
    assert Q.run(cli_cfg, max_ticks=2, poll_interval_s=0.01) == 2
    failed = [r for r in Q.read_journal(cli_cfg) if r["kind"] == "system_timeline_failed"]
    assert [r["error"] for r in failed] == ["ValueError: broken"] * 2
    assert SC.RUNNER_KINDS["system_timeline_failed"] == ("error",)


# ---- SPEC-0884: machine samples and memory kills ----------------------------------------------

def test_a_memory_kill_row_is_a_record_with_the_campaign_and_the_persona(cfg):
    cid = "SPEC-0001-20261225-aaaa"
    journal(cfg, jrow(0, "start"), jrow(5, "oom_kill", campaign=cid, project="P", machine=ST.LOCAL,
                                        what="persona implementer", run_id="001-implementer",
                                        count=2, message="out of memory"),
            jrow(5, "oom_kill", campaign=cid, project="P", machine=ST.LOCAL,
                 what="gate tests", run_id="001-tests.json", count=1, message=None))
    ST.sync(cfg, now=at(10))
    doc = ST.report(cfg, since=at(0), until=at(10), now=at(10))
    kills = [p for p in doc["periods"] if p["what"] == "oom_kill"]
    assert [(p["kind"], p["project"], p["machine"], p["refs"], p["cost_h"]) for p in kills] == [
        ("resource", "P", "local", [cid, "001-implementer"], None),
        ("resource", "P", "local", [cid, "001-tests.json"], None)]
    assert kills[0]["why"] == f"persona implementer of {cid} (001-implementer), 2 processes"
    assert kills[1]["why"].startswith("gate tests of " + cid)
    assert SC.RUNNER_KINDS["oom_kill"] == ("campaign", "what", "count")


def test_the_sync_samples_the_machine_and_the_report_sums_it(cfg, monkeypatch, tmp_path):
    proc = tmp_path / "proc"
    (proc / "pressure").mkdir(parents=True)
    (proc / "meminfo").write_text("MemTotal: 8192000 kB\nMemAvailable: 2048000 kB\n")
    monkeypatch.setattr(RSM, "PROC", str(proc))
    monkeypatch.setattr(GS, "held", lambda cfg, key: [1, 2])
    ticks = iter([0.0, 0.002, 1.0, 1.003])
    monkeypatch.setattr(MH.time, "thread_time", lambda: next(ticks))
    for m, agents in ((0, 3), (1, 1)):
        (proc / "stat").write_text(f"cpu  {100 + 300 * m} 0 0 {900 + 100 * m} 0 0 0 0\n")
        ST.sync(cfg, sample={"occupied": 1, "slots": 2, "agents": agents}, now=at(m))
    ST.sync(cfg, now=at(3))                         # a reader takes no sample
    assert [(r["agents"], r["tests"]) for r in MH.read(cfg)] == [(3, 2), (1, 2)]
    doc = ST.report(cfg, since=at(0), until=at(5), now=at(5))
    assert doc["machine"] == {
        "rows": 2, "mem_available_mb": 2000, "cpu_busy": {"mean": 0.75, "peak": 0.75},
        "cpu_stall": None, "mem_stall": None, "io_stall": None, "agents": 3, "tests": 2}
    assert doc["monitor"] == {"cpu_s": 0.003, "span_s": 60.0, "share": 0.003 / 60}
    cid = "SPEC-0001-20261225-aaaa"
    journal(cfg, jrow(2, "oom_kill", campaign=cid, what="gate tests", count=1, machine=ST.LOCAL))
    ST.sync(cfg, now=at(3))
    # the command reads the same files through a whole CLI config
    full = make_cfg(tmp_path, tmp_path, tmp_path / "script.json")
    full["data_dir"], full["cache_dir"] = cfg["data_dir"], cfg["cache_dir"]
    window = ["system", "timeline", "--since", ts(0), "--until", ts(5)]
    r = run_cli(full, monkeypatch, window)
    assert r.exit_code == 0, (r.output, r.exception)
    out = r.output
    assert "machine: lowest available memory 2000 MB, cpu busy 75% (peak 75%), most agents 3" in out
    assert "monitor: 0.003 s cpu over 60 s (0.0050% of one cpu)" in out
    assert f"resource oom_kill  local  gate tests of {cid}" in out
    js = json.loads(run_cli(full, monkeypatch, [*window, "--json"]).output)
    assert js["machine"]["agents"] == 3 and js["monitor"]["span_s"] == 60.0
    assert [p["refs"] for p in js["periods"] if p["what"] == "oom_kill"] == [[cid]]


def test_a_failing_machine_sample_is_a_gap_not_a_failed_sync(cfg, monkeypatch):
    monkeypatch.setattr(MH, "sample", lambda *a: 1 / 0)
    gaps = ST.sync(cfg, sample={"occupied": 0, "slots": 1}, now=at(0))
    assert any(g.startswith("machine sample: ZeroDivisionError") for g in gaps)
    assert ST.report(cfg, since=at(-1), until=at(1), now=at(1))["machine"]["rows"] == 0


def test_the_runner_passes_the_persona_runs_in_flight(cfg, monkeypatch):
    asked = []
    monkeypatch.setattr(ST, "sync", lambda cfg, sample=None: asked.append(sample))

    class Future:
        def __init__(self, done):
            self.done = lambda: done

    class Flight:
        def __init__(self, kind, *done):
            step = type("S", (), {"kind": kind})()
            self.tasks = [(step, Future(d), None) for d in done]

    pool = Q.StepPool()
    pool.flights = {"a": Flight("spec_review", False, False, True), "b": Flight("gate", False),
                    "c": Flight("implement", False)}
    report = Q.TickReport()
    Q._system_timeline(cfg, report, pool)
    assert asked[0]["agents"] == 3


def test_the_run_loop_gives_the_sample_its_pool(tmp_path, monkeypatch, code_repo):
    asked = []
    monkeypatch.setattr(ST, "sync", lambda cfg, sample=None, **kw: asked.append(sample))
    monkeypatch.setattr(Q.StepPool, "agent_runs", lambda self: 7)
    Q.run(make_cfg(tmp_path, code_repo.root, tmp_path / "script.json"), once=True)
    assert [s["agents"] for s in asked if s is not None] == [7]


def test_low_temp_is_one_period_from_pressure_to_none(cfg, monkeypatch):
    """SPEC-0887: no margin to close; `why` names the space, or the inodes when only they are
    short."""
    limits = {"tmp_min_free_mb": 512, "tmp_min_free_inodes_pct": 10}
    state = [None]
    monkeypatch.setattr(EV, "temp_pressure", lambda cfg: state[0] and {
        "path": "/tmp", "free_mb": state[0][0], "free_inodes_pct": state[0][1],
        "thresholds": limits})
    sample(cfg, 0)
    assert of(cfg, "resource", what="low_temp") == []
    for m, now in [(1, (502, 90.0)), (2, (400, 90.0)), (3, None), (4, (900, 9.0)), (5, None)]:
        state[0] = now
        sample(cfg, m)
    state[0] = (502, 90.0)
    sample(cfg, 6)

    def unreadable(cfg):
        raise OSError("gone")

    monkeypatch.setattr(EV, "temp_pressure", unreadable)    # it opens and closes nothing
    sample(cfg, 7)
    got = of(cfg, "resource", what="low_temp")
    assert got.pop()["end"] is None
    assert [(r["machine"], r["start"], r["end"], r["why"]) for r in got] == [
        ("local", ts(1), ts(3), "502 MB free in /tmp"),
        ("local", ts(4), ts(5), "9% of inodes free in /tmp")]


# ---- SPEC-0893: usage levels ------------------------------------------------------------------

def _levels(cfg, percent, *, reset, first=0, window="five_hour"):
    UV.levels_path(cfg).write_text(json.dumps({"levels": {f"claude:{window}": {
        "percent": percent, "reset_at": at(reset).timestamp(), "status": "allowed",
        "reported_at": at(first).timestamp(), "first_at": at(first).timestamp(),
        "overage": False, "points": []}}}), encoding="utf-8")


def _usage(cfg):
    return [r for r in ST._records(cfg)[0].values() if r["kind"] == "usage"]


def test_usage_record_per_window_and_reset_with_its_latest_percent(cfg):
    _levels(cfg, 35.4, reset=300)
    ST.sync(cfg, now=at(1))
    [rec] = _usage(cfg)
    assert (rec["what"], rec["why"], rec["backend"], rec["level"]) == \
        ("level", "5-hour limit", "claude", 35)
    assert (rec["start"], rec["end"], rec["source"]) == (ST._iso(at(0)), None, "usage_levels")
    written = ST.log_path(cfg).read_text()
    _levels(cfg, 35.9, reset=300)                   # the same whole percent: nothing new
    ST.sync(cfg, now=at(2))
    assert ST.log_path(cfg).read_text() == written
    _levels(cfg, 36, reset=300)
    ST.sync(cfg, now=at(3))
    assert [r["level"] for r in _usage(cfg)] == [36]
    ST.sync(cfg, now=at(301))                       # the reset
    [rec] = _usage(cfg)
    assert rec["end"] == ST._iso(at(300))


def test_a_new_window_ends_the_old_usage_record(cfg):
    _levels(cfg, 90, reset=300)
    ST.sync(cfg, now=at(1))
    _levels(cfg, 2, reset=600, first=100)           # replaced before the old reset
    ST.sync(cfg, now=at(101))
    old_, new = sorted(_usage(cfg), key=lambda r: r["id"])
    assert (old_["end"], old_["level"]) == (ST._iso(at(100)), 90)
    assert (new["end"], new["level"]) == (None, 2)
    _levels(cfg, 5, reset=900, first=50, window="seven_day")
    ST.sync(cfg, now=at(102))
    assert sorted(r["why"] for r in _usage(cfg) if r["end"] is None) == \
        ["5-hour limit", "weekly limit"]


def test_a_usage_record_ends_when_reports_no_longer_name_its_window(cfg):
    _levels(cfg, 97.0, reset=300)
    ST.sync(cfg, now=at(10))
    doc = UV.load(cfg)
    doc["levels"]["claude:five_hour"]["gone_at"] = at(12).timestamp()
    UV.levels_path(cfg).write_text(json.dumps(doc))
    ST.sync(cfg, now=at(20))
    [rec] = _usage(cfg)
    assert rec["end"] == ST._iso(at(12))


def test_usage_records_explain_no_wait_and_other_records_have_no_level(cfg):
    _levels(cfg, 100, reset=300)
    campaign(cfg, "c1", "P", (0, "usage_limit", "claude"))
    ST.sync(cfg, now=at(5))
    ST._append(cfg, [ST._record("main", "failing", ts(0), source="events", project="P")])
    doc = ST.report(cfg, since=at(0), until=at(60), now=at(60))
    got = {p["kind"]: p for p in doc["periods"]}
    assert got["usage"]["cost_h"] is None and got["usage"]["level"] == 100
    assert got["main"]["level"] is None
    assert ST._explains(got["usage"]) is None


def test_the_cli_prints_a_usage_record_with_its_percent(cfg, capsys):
    from nightwright.agentic import cli_system as CY
    _levels(cfg, 42, reset=300)
    ST.sync(cfg, now=at(1))
    CY._print(ST.report(cfg, since=at(0), until=at(60), now=at(60)))
    [line] = [x for x in capsys.readouterr().out.splitlines() if "usage level" in x]
    assert "claude" in line and "5-hour limit" in line and "42%" in line


def test_worker_boxes_have_their_own_summaries(cfg, monkeypatch):
    """SPEC-0890: `workers` in the report and the command; the runner's `machine` and `monitor`
    stay about its own machine."""
    now = dt.datetime.now().astimezone()

    def row(minutes, **kw):
        return {"schema": MH.SCHEMA, "at": (now - dt.timedelta(minutes=minutes)).isoformat(),
                "span_s": 30, "n": 1, "mem_available_mb": 900, "agents": 0, "tests": 1,
                "cpu_busy": 0.5, "cost_ms": 3.0, **kw}
    empty = ST.report(cfg)
    assert empty["workers"] == {}
    MH.keep_rows(cfg, "box", [row(1, host="n1"), row(2, host="n2", mem_available_mb=50, tests=3),
                              row(3 * 24 * 60, host="n1")])
    MH.keep_rows(cfg, "other", [row(1, host="n3", span_s=0)])
    MH.named_path(cfg, "n9").write_text(json.dumps(row(1, host="n9")) + "\n")  # a box's own file
    got = ST.report(cfg)
    assert (got["machine"], got["monitor"]) == (empty["machine"], empty["monitor"])
    assert list(got["workers"]) == ["box", "other"]
    box = got["workers"]["box"]
    assert box["rows"] == 2 and box["machine"]["mem_available_mb"] == 50
    assert box["machine"]["tests"] == 3 and box["monitor"]["share"] == pytest.approx(0.0001)
    assert got["workers"]["other"]["monitor"]["share"] is None
    cfg = {**cfg, "config_dir": cfg["data_dir"]}
    out = run_cli(cfg, monkeypatch, ["system", "timeline"])
    assert out.exit_code == 0, out.output
    (line,) = [ln for ln in out.output.splitlines() if ln.startswith("worker box:")]
    assert "2 samples" in line and "most tests 3" in line and "monitor 0.0100%" in line
    out = run_cli(cfg, monkeypatch, ["system", "timeline", "--json"])
    assert json.loads(out.output)["workers"]["box"]["rows"] == 2
    (counted,) = [r for r in DU.usage(cfg)["sources"] if r["id"] == "system-timeline"]
    assert counted["files"] >= 4        # box, other, n9 and the timeline's own


# ---- SPEC-0899: the levels Cursor and Pi report -------------------------------------------------

def _pi_level(cfg, key, percent, *, reset=None, first=0, reported=None):
    path = UV.levels_path(cfg)
    doc = UV.load(cfg)
    doc["levels"][key] = {
        "percent": percent, "reset_at": None if reset is None else at(reset).timestamp(),
        "status": None, "first_at": at(first).timestamp(),
        "reported_at": at(first if reported is None else reported).timestamp(),
        "overage": False, "points": []}
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_usage_record_of_another_backend_also_without_a_percent(cfg):
    _pi_level(cfg, "pi/chatgpt:120m", 41, reset=300)
    _pi_level(cfg, "cursor:rate_limit", None, reset=200)
    ST.sync(cfg, now=at(1))
    got = {r["backend"]: r for r in _usage(cfg)}
    assert (got["pi/chatgpt"]["why"], got["pi/chatgpt"]["level"]) == ("2-hour limit", 41)
    assert (got["cursor"]["why"], got["cursor"]["level"], got["cursor"]["end"]) == \
        ("rate limit", None, None)
    assert got["cursor"]["id"] == f"usage:cursor:rate_limit:{int(at(200).timestamp())}"
    ST.sync(cfg, now=at(201))
    assert {r["backend"]: r["end"] for r in _usage(cfg)} == \
        {"cursor": ST._iso(at(200)), "pi/chatgpt": None}


def test_usage_record_without_a_reset_time_ends_a_day_after_the_latest_report(cfg):
    day = 24 * 60
    _pi_level(cfg, "cursor:rate_limit", 100)
    ST.sync(cfg, now=at(1))
    [rec] = _usage(cfg)
    assert rec["id"] == f"usage:cursor:rate_limit:first-{int(at(0).timestamp())}"
    assert (rec["why"], rec["level"], rec["end"]) == ("rate limit", 100, None)
    _pi_level(cfg, "cursor:rate_limit", 100, reported=60)
    ST.sync(cfg, now=at(day + 59))                  # still shown
    assert [r["end"] for r in _usage(cfg)] == [None]
    ST.sync(cfg, now=at(day + 90))
    [rec] = _usage(cfg)
    assert rec["end"] == ST._iso(at(day + 60))


def test_usage_record_without_a_reset_time_ends_when_another_window_takes_its_place(cfg):
    _pi_level(cfg, "pi/chatgpt:primary", 10)
    ST.sync(cfg, now=at(1))
    _pi_level(cfg, "pi/chatgpt:primary", 2, reset=600, first=100)
    ST.sync(cfg, now=at(101))
    old_, new = sorted(_usage(cfg), key=lambda r: r["start"])
    assert (old_["end"], old_["level"]) == (ST._iso(at(100)), 10)
    assert (new["end"], new["level"]) == (None, 2)


def test_periods_ends_what_a_stopped_runner_left_open_and_writes_nothing(cfg, monkeypatch):
    """SPEC-0903: the reader's records on their own."""
    journal(cfg, jrow(0, "start"))
    sample(cfg, 1, occupied=2, slots=2)
    before = ST.log_path(cfg).read_text(), ST.state_path(cfg).read_text()
    held, gaps = ST.periods(cfg, now=at(30))
    assert [r["end"] for r in held if r["kind"] == "runner"] == [None] and gaps == []
    monkeypatch.setattr(L, "is_held", lambda cfg: False)
    found, _ = ST.periods(cfg, now=at(30))
    assert {(r["what"], r["end"]) for r in found if r["kind"] in ("runner", "slots")} >= {
        ("up", ts(1)), ("full", ts(1)), ("stopped", None)}
    assert (ST.log_path(cfg).read_text(), ST.state_path(cfg).read_text()) == before
    doc = ST.report(cfg, since=at(0), until=at(30), now=at(30))
    assert [p["id"] for p in doc["periods"]] == [
        r["id"] for r in sorted(found, key=lambda r: r["start"])]
    assert all(set(p) - set(r) == {"waiting_h", "cost_h"} for p, r in zip(
        doc["periods"], sorted(found, key=lambda r: r["start"])))


def test_held_periods_are_recorded_end_after_a_stopped_runner_and_carry_their_cost(cfg):
    """SPEC-0900"""
    from nightwright.agentic import usage_forecast as UF
    held = {("claude", "five_hour"): {"c2", "c1"}}
    for m in (0, 5):
        UF.note_holds(cfg, held, at(m).timestamp())
    ST.sync(cfg, now=at(6))
    [rec] = of(cfg, "usage", what="held")
    assert (rec["backend"], rec["why"], rec["refs"], rec["end"]) \
        == ("claude", "5-hour limit", ["c1", "c2"], None)
    ST.sync(cfg, now=at(16))                       # no tick saw it for over ten minutes
    [rec] = of(cfg, "usage", what="held")
    assert rec["end"] == ts(5)
    campaign(cfg, "c1", "P", (1, "usage_limit", "claude"), (4, "campaign_slot", None))
    [period] = [p for p in ST.report(cfg, since=at(0), until=at(20), now=at(20))["periods"]
                if p["what"] == "held"]
    assert period["cost_h"] == pytest.approx(0.05)


def test_each_backend_and_window_has_its_own_held_period_and_an_ended_one_keeps_its_end(cfg):
    """SPEC-0900"""
    from nightwright.agentic import usage_forecast as UF
    UF.note_holds(cfg, {("claude", "five_hour"): {"c1"}, ("claude", "seven_day"): {"c2"}},
                  at(0).timestamp())
    UF.note_holds(cfg, {("claude", "seven_day"): {"c2"}}, at(3).timestamp())
    ST.sync(cfg, now=at(4))
    ST.sync(cfg, now=at(5))                        # a later sync leaves the open one open
    assert sorted((r["why"], r["end"]) for r in of(cfg, "usage", what="held")) \
        == [("5-hour limit", ts(3)), ("weekly limit", None)]


def test_a_workers_idle_summary_covers_only_the_rows_marked_idle(cfg, monkeypatch):
    """SPEC-0907: `workers.<name>.idle`; a row without the mark is not idle, zero counts or not."""
    now = dt.datetime.now().astimezone()

    def row(minutes, host="n1", **kw):
        return {"schema": MH.SCHEMA, "at": (now - dt.timedelta(minutes=minutes)).isoformat(),
                "host": host, "span_s": 120, "n": 1, "mem_available_mb": 900, "agents": 0,
                "tests": 0, "cpu_busy": 0.9, "cost_ms": 3.0, **kw}
    MH.keep_rows(cfg, "box", [row(1, mem_available_mb=10), row(2, idle=True, cpu_busy=0.2),
                              row(3, idle=True, cpu_busy=0.4, mem_available_mb=500),
                              row(4, idle=False, cpu_busy=1.0, mem_available_mb=20)])
    MH.keep_rows(cfg, "old", [row(1, host="n2")])
    got = ST.report(cfg)["workers"]
    idle = got["box"]["idle"]
    assert (idle["rows"], idle["machine"]["rows"], idle["machine"]["mem_available_mb"]) == \
        (2, 2, 500)
    assert idle["machine"]["cpu_busy"] == {"mean": pytest.approx(0.3), "peak": 0.4}
    assert got["box"]["rows"] == 4 and got["box"]["machine"]["mem_available_mb"] == 10
    assert got["box"]["machine"]["cpu_busy"]["peak"] == 1.0
    assert got["box"]["monitor"]["span_s"] == 480
    assert got["old"]["idle"] is None
    cfg = {**cfg, "config_dir": cfg["data_dir"]}
    out = run_cli(cfg, monkeypatch, ["system", "timeline"])
    assert out.exit_code == 0, out.output
    lines = {ln.split(":")[0]: ln for ln in out.output.splitlines() if ln.startswith("worker ")}
    assert "idle (2 samples, cpu busy 30%, lowest available memory 500 MB)" in lines["worker box"]
    assert "idle" not in lines["worker old"]
    out = run_cli(cfg, monkeypatch, ["system", "timeline", "--json"])
    doc = json.loads(out.output)["workers"]
    assert doc["box"]["idle"]["rows"] == 2 and doc["old"]["idle"] is None


def test_a_workers_slurm_nodes_are_summed_apart_from_its_machine(cfg, monkeypatch):
    """SPEC-0964: `workers.<name>.nodes`; their cost joins the worker's monitor."""
    now = dt.datetime.now().astimezone()

    def stamp(minutes):
        return (now - dt.timedelta(minutes=minutes)).isoformat()

    def row(minutes, **kw):
        return {"schema": MH.SCHEMA, "at": stamp(minutes), "host": "n0", "span_s": 100, "n": 1,
                "mem_available_mb": 900, "agents": 0, "tests": 0, "idle": True, "cpu_busy": 0.5,
                "cost_ms": 3.0, **kw}

    def node(minutes, name, load, **kw):
        return {"schema": MH.NODE_SCHEMA, "at": stamp(minutes), "node": name, "state": "idle",
                "load": load, "cpus": 8, "alloc_cpus": 0, "mem_free_mb": 5000, "mem_mb": 64000,
                "n": 1, "cost_ms": 0, **kw}
    MH.keep_rows(cfg, "box", [row(1)])
    before = ST.report(cfg)
    assert before["workers"]["box"]["nodes"] is None
    rows = [node(1, "n1", 2.0, alloc_cpus=4, mem_free_mb=700, cost_ms=5.0),
            node(11, "n1", 6.0, peak={"load": 10.0}),       # a merged row's highest load
            node(1, "n2", 1.0, mem_free_mb=None), node(3 * 24 * 60, "old", 99.0, cost_ms=9000.0)]
    MH.keep_node_rows(cfg, "box", rows)
    MH.keep_node_rows(cfg, "only", [node(1, "n3", 4.0, cost_ms=7.0)])
    got = ST.report(cfg)
    assert (got["machine"], got["monitor"]) == (before["machine"], before["monitor"])
    box = got["workers"]["box"]
    for key in ("rows", "machine", "idle"):
        assert box[key] == before["workers"]["box"][key]
    assert box["nodes"] == {
        "n1": {"rows": 2, "cpus": 8, "load": {"mean": 4.0, "peak": 10.0}, "alloc_cpus": 4,
               "mem_free_mb": 700},
        "n2": {"rows": 1, "cpus": 8, "load": {"mean": 1.0, "peak": 1.0}, "alloc_cpus": 0,
               "mem_free_mb": None}}
    assert box["monitor"] == {"cpu_s": 0.008, "span_s": 100, "share": pytest.approx(0.00008)}
    only = got["workers"]["only"]
    assert (only["rows"], only["idle"], list(only["nodes"])) == (0, None, ["n3"])
    assert only["monitor"] == {"cpu_s": 0.007, "span_s": 0, "share": None}
    cfg = {**cfg, "config_dir": cfg["data_dir"]}
    out = run_cli(cfg, monkeypatch, ["system", "timeline"])
    assert out.exit_code == 0, out.output
    lines = [ln for ln in out.output.splitlines() if ln.startswith("worker ")]
    assert [ln.split(":")[0] for ln in lines] == ["worker box nodes", "worker box",
                                                  "worker only nodes"]
    assert lines[0] == ("worker box nodes: 2 nodes, highest load per cpu 1.25, "
                        "lowest free memory 700 MB")
    out = run_cli(cfg, monkeypatch, ["system", "timeline", "--json"])
    assert json.loads(out.output)["workers"]["box"]["nodes"]["n1"]["load"]["peak"] == 10.0


def test_node_lines_leave_out_what_no_node_says(capsys):
    from nightwright.agentic import cli_system as CY
    CY._print_nodes("box", {"n1": {"cpus": None, "load": {"mean": 1, "peak": 1},
                                   "mem_free_mb": None}})
    assert capsys.readouterr().out.strip() == "worker box nodes: 1 nodes"
