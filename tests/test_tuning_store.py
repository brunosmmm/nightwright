"""SPEC-0974: the collected facts, and apply / undo on `config.yaml` and `workers.json`."""
import datetime as dt
import json
import os
from types import SimpleNamespace

import pytest
import yaml

from nightwright.agentic import config_edit as CE
from nightwright.agentic import local_memory as LM
from nightwright.agentic import machine_history as MH
from nightwright.agentic import queue as Q
from nightwright.agentic import schemas as SC
from nightwright.agentic import store as S
from nightwright.agentic import system_timeline as ST
from nightwright.agentic import tuning as T
from nightwright.agentic import tuning_facts as TF
from nightwright.agentic import tuning_store as TS
from nightwright.agentic import workers as WK
from tuning_world import CONFIG, cfg_for, record_use

pytestmark = pytest.mark.fast


def test_facts_from_the_timeline_samples_and_run_records(tmp_path):
    cfg = cfg_for(tmp_path)
    now = record_use(cfg)
    cache = {}
    facts = {(f.setting, f.machine): f for f in TF.collect(cfg, cache, now)}
    tests = facts[("test_slots", "local")]
    assert tests.current == 2 and tests.measured and len(tests.periods) == 6
    assert len(tests.samples) == 36 and [r.peak_mb for r in tests.runs] == [1500]
    assert {w[0] for w in tests.waits} == {"c1"}
    assert facts[("agent_slots", "local")].current == 2
    assert list(cache["runs"]) == ["c1:g1.0"]
    assert [r.id for r in TF.read_runs(cfg, cache, now)] == ["c1:g1.0"]      # read once


def test_computing_writes_no_setting(tmp_path):
    cfg = cfg_for(tmp_path)
    record_use(cfg)
    doc = TS.recompute(cfg)
    assert [r["status"] for r in doc["records"].values()] == ["open"]
    view = TS.view(cfg)
    assert view["lines"][0]["actions"] == ["apply", "dismiss"] and view["note"] is None
    assert (tmp_path / "dotfiles.yaml").read_text() == CONFIG


def test_nothing_recorded_reads_not_enough_data(tmp_path, monkeypatch):
    monkeypatch.delenv(LM.OFF_ENV, raising=False)
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    cfg = cfg_for(tmp_path)
    TS.recompute(cfg)
    assert TS.view(cfg) == {"lines": [], "note": "Setting advice: not enough data"}


def advised(tmp_path, config=CONFIG):
    cfg = cfg_for(tmp_path, config)
    record_use(cfg)
    rid, = TS.recompute(cfg)["records"]
    return cfg, rid, tmp_path / "dotfiles.yaml"


def test_apply_and_undo_keep_every_other_byte(tmp_path):
    cfg, rid, real = advised(tmp_path)
    os.chmod(real, 0o600)
    rec = TS.apply(cfg, rid, "me")
    assert real.read_text() == CONFIG.replace("slots: 2    # two", "slots: 3    # two")
    assert (rec["status"], rec["by"], rec["previous"], rec["created"]) == ("applied", "me", "2", [])
    assert (tmp_path / "cfg" / "config.yaml").is_symlink() and real.stat().st_mode & 0o777 == 0o600
    assert TS.view(cfg)["lines"][-1]["actions"] == ["undo"]
    with pytest.raises(TS.Refused, match="applied, not open"):
        TS.apply(cfg, rid, "me")
    assert TS.undo(cfg, rid, "me")["status"] == "undone" and real.read_text() == CONFIG
    with pytest.raises(TS.Refused, match="undone, not applied"):
        TS.undo(cfg, rid, "me")


def test_refusals_when_the_value_changed_meanwhile(tmp_path):
    cfg, rid, real = advised(tmp_path)
    changed = CONFIG.replace("slots: 2", "slots: 5")
    real.write_text(changed)
    with pytest.raises(TS.Refused, match="now 5, not 2"):
        TS.apply(cfg, rid, "me")
    assert real.read_text() == changed
    real.write_text(CONFIG)
    TS.apply(cfg, rid, "me")
    real.write_text(changed)
    with pytest.raises(TS.Refused, match="now 5, not 3"):
        TS.undo(cfg, rid, "me")
    assert real.read_text() == changed
    with pytest.raises(TS.Refused, match="no recommendation"):
        TS.apply(cfg, "tn-00000000", "me")


@pytest.mark.parametrize("config, created", [
    ("# only this\ntimezone: UTC\nagentic:\n  poll_interval_s: 1  # keep\n", ["agentic.gates"]),
    ("# only this\ntimezone: UTC", ["agentic", "agentic.gates"]),
])
def test_apply_and_undo_with_missing_parents(tmp_path, config, created):
    cfg, rid, real = advised(tmp_path, config)
    rec = TS.apply(cfg, rid, "me")
    assert yaml.safe_load(real.read_text())["agentic"]["gates"] == {"slots": 3}
    assert rec["created"] == created and rec["previous"] is None and "# only this" in real.read_text()
    TS.undo(cfg, rid, "me")
    assert real.read_text().rstrip("\n") == config.rstrip("\n")


@pytest.mark.parametrize("config", ["", "a: 1\n", "agentic:\n  poll_interval_s: 1\n",
                                    "agentic:\n  profiles:\nb: 2\n"])
def test_a_profile_slot_key_is_added_and_removed(tmp_path, config):
    path = tmp_path / "config.yaml"
    path.write_text(config)
    keys = ("agentic", "profiles", "balanced", "slots")
    got = CE.set_key(path, keys, "3")
    assert yaml.safe_load(path.read_text())["agentic"]["profiles"]["balanced"] == {"slots": 3}
    CE.remove_key(path, keys, got["created"])
    assert path.read_text() == config


def test_a_quoted_value_is_restored_as_written(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text('agentic:\n  local_memory_max: "60%"  # share\n')
    got = CE.set_key(path, ("agentic", "local_memory_max"), "5000M")
    assert path.read_text() == "agentic:\n  local_memory_max: 5000M  # share\n"
    CE.set_key(path, ("agentic", "local_memory_max"), got["previous"])
    assert path.read_text() == 'agentic:\n  local_memory_max: "60%"  # share\n'


@pytest.mark.parametrize("config", [
    "agentic: {gates: {}}\n",                      # written on one line
    "agentic: 5\n",                                # not a mapping
    "agentic:\n  gates:\n    slots: [2]\n",        # not a plain value
    "agentic: [\n",                                # cannot be read
    "x: &a\n  slots: 2\nagentic:\n  gates: *a\n",  # the edit would change `x` too
])
def test_an_unsafe_edit_is_refused_with_the_line_to_write(tmp_path, config):
    path = tmp_path / "config.yaml"
    path.write_text(config)
    with pytest.raises(CE.Refused, match="edit it by hand: agentic.gates.slots: 3"):
        CE.set_key(path, ("agentic", "gates", "slots"), "3")
    assert path.read_text() == config


def test_a_worker_slot_is_written_to_the_registry(tmp_path):
    cfg = cfg_for(tmp_path)
    WK.update(cfg, lambda records: records.append({"name": "box", "ssh": "h", "slots": 2}))
    doc = TS.load(cfg)
    doc["records"]["tn-0000000a"] = {"id": "tn-0000000a", "status": "open", "from": 2, "to": 3,
                                     "setting": "test_slots", "machine": "box"}
    TS._save(cfg, doc)
    TS.apply(cfg, "tn-0000000a", "me")
    assert WK.read_strict(cfg) == [{"name": "box", "ssh": "h", "slots": 3}]
    WK.update(cfg, lambda records: records[0].update(slots=4))
    with pytest.raises(TS.Refused, match="now 4, not 3"):
        TS.undo(cfg, "tn-0000000a", "me")
    WK.update(cfg, lambda records: records[0].update(slots=3))
    TS.undo(cfg, "tn-0000000a", "me")
    assert WK.read_strict(cfg)[0]["slots"] == 2
    assert (tmp_path / "dotfiles.yaml").read_text() == CONFIG
    with pytest.raises(TS.Refused, match="changed meanwhile"):
        TS._set_worker(cfg, "box", 9, 3)


def test_the_runner_recomputes_hourly_and_a_failure_does_not_fail_the_tick(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    calls = []

    def boom(*a):
        calls.append(a)
        raise RuntimeError("boom")
    monkeypatch.setattr(TF, "collect", boom)
    pool = SimpleNamespace(runner_since="2026-01-01T00:00:00+00:00")
    TS.on_tick(cfg, SimpleNamespace(runner_since=None))        # a one-shot tick does nothing
    assert calls == []
    TS.on_tick(cfg, pool)
    TS.on_tick(cfg, pool)                                      # under an hour later
    assert len(calls) == 1
    journal = [json.loads(line) for line in
               (tmp_path / "data" / "agentic" / "runner.jsonl").read_text().splitlines()]
    assert [r["error"] for r in journal if r["kind"] == "tuning_failed"] == ["RuntimeError: boom"]


def test_the_run_memory_limit_is_applied_in_megabytes_and_restored_as_written(tmp_path,
                                                                              monkeypatch):
    monkeypatch.delenv(LM.OFF_ENV, raising=False)
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    cfg = cfg_for(tmp_path)
    have = TF.memory_value(TS.fresh(cfg))                      # 60% of this machine's RAM
    doc = TS.load(cfg)
    doc["records"]["tn-0000000b"] = {"id": "tn-0000000b", "status": "open", "from": have,
                                     "to": 500, "setting": "run_memory", "machine": "local"}
    TS._save(cfg, doc)
    TS.apply(cfg, "tn-0000000b", "me")
    assert (tmp_path / "dotfiles.yaml").read_text() == CONFIG.replace("60%", "500M")
    TS.undo(cfg, "tn-0000000b", "me")
    assert (tmp_path / "dotfiles.yaml").read_text() == CONFIG


def test_an_apply_another_setting_overrides_is_taken_back(tmp_path, monkeypatch):
    cfg, rid, real = advised(tmp_path)
    real_current = TS.current
    seen = []
    monkeypatch.setattr(TS, "current",
                        lambda c, rec: seen.append(1) or (real_current(c, rec) if len(seen) == 1
                                                          else 2))
    with pytest.raises(TS.Refused, match="overrides it"):
        TS.apply(cfg, rid, "me")
    assert real.read_text() == CONFIG and TS.load(cfg)["records"][rid]["status"] == "open"


def test_a_recompute_that_raises_leaves_the_queue_tick_running(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    real = TS.on_tick
    monkeypatch.setattr(TS, "on_tick", lambda c, pool: real(c, SimpleNamespace(runner_since="x")))

    def boom(*a):
        raise RuntimeError("boom")
    monkeypatch.setattr(TF, "collect", boom)
    Q.tick(cfg)
    assert SC.RUNNER_KINDS["tuning_failed"] == ("error",)
    journal = (tmp_path / "data" / "agentic" / "runner.jsonl").read_text()
    assert "tuning_failed" in journal and "RuntimeError: boom" in journal


def test_the_runner_computes_without_writing_a_setting(tmp_path):
    cfg = cfg_for(tmp_path)
    record_use(cfg)
    TS.on_tick(cfg, SimpleNamespace(runner_since="x"))
    assert [r["status"] for r in TS.load(cfg)["records"].values()] == ["open"]
    assert (tmp_path / "dotfiles.yaml").read_text() == CONFIG


def test_facts_of_workers_persona_runs_holds_and_low_disk(tmp_path):
    cfg = cfg_for(tmp_path)
    now = record_use(cfg)
    WK.update(cfg, lambda records: records.extend([
        {"name": "box", "ssh": "h", "slots": 3}, {"name": "slurm", "ssh": "h"},
        {"name": "off", "ssh": "h", "enabled": False}]))
    when = lambda h: (now - dt.timedelta(days=1)).replace(hour=h, minute=0, second=0,
                                                          microsecond=0)
    MH.named_path(cfg, "box").write_text(json.dumps(
        {"schema": MH.SCHEMA, "at": when(11).isoformat(), "span_s": 30, "host": "h",
         "mem_available_mb": 100}) + "\n")
    ST._append(cfg, [
        ST._record("usage", "held", when(10).isoformat(), end=when(12).isoformat(),
                   source="usage_holds", backend="claude", refs=["c9"]),
        ST._record("resource", "low_disk", when(10).isoformat(), end=when(11).isoformat(),
                   source="sample", machine="local")])
    ledger = S.campaign_dir(cfg, "c1") / "ledger.jsonl"
    common = {"schema": "nw.ledger.event.v1", "campaign": "c1", "by": "tick",
              "ts": when(15).isoformat()}
    with ledger.open("a") as f:
        f.write(json.dumps({**common, "seq": 200, "type": "run.end", "run_id": "r1",
                            "persona": "implementer", "model": "m1", "backend": "claude",
                            "cost_usd": 2.5, "duration_s": 60, "timed_out": True,
                            "resources": {"used": {"max_rss_mb": 700, "oom_kills": 1},
                                          "limit": {"ram_mb": 4000}}}) + "\n")
        f.write(json.dumps({**common, "seq": 201, "type": "gate", "gate_seq": 2,
                            "worker": "box", "results": [
                                {"name": "t", "ok": False, "infra": "oom", "duration_s": 5,
                                 "tail": "x\nout of memory: killed at the local memory limit (y)\n",
                                 "resources": {"used": {"max_rss_mb": 900,
                                                        "scope_peak_mb": 5}}}]}) + "\n")
    cache = {}
    facts = {(f.setting, f.machine): f for f in TF.collect(cfg, cache, now)}
    assert ("test_slots", "off") not in facts
    box = facts[("test_slots", "box")]
    assert box.current == 3 and box.measured and not facts[("test_slots", "slurm")].measured
    gate, = box.runs
    assert gate.peak_mb == 900 and T.kill_kind(gate) == "own"     # a worker gate: max_rss_mb
    agent = facts[("agent_slots", "local")]
    persona, = agent.runs
    assert (persona.role, persona.model, persona.backend, persona.cost, persona.timed_out,
            persona.peak_mb, persona.limit_mb) == \
        ("implementer", "m1", "claude", 2.5, True, 700, 4000)
    assert (when(10), when(12)) in agent.limits and "claude" in agent.limited_backends
    assert ("c9", when(10), when(12)) in agent.limited
    assert agent.low == [(when(10), when(11))]
    TF.read_runs(cfg, cache, now + dt.timedelta(days=40))
    assert cache["runs"] == {}                                     # dropped after 30 days


def test_a_refused_edit_leaves_the_record_open(tmp_path):
    cfg, rid, real = advised(tmp_path, "agentic: {poll_interval_s: 1}\n")
    with pytest.raises(TS.Refused, match="edit it by hand"):
        TS.apply(cfg, rid, "me")
    assert TS.load(cfg)["records"][rid]["status"] == "open"
    with pytest.raises(CE.Refused, match="the key is not there"):
        CE.remove_key(real, ("agentic", "local_memory_max"))


def test_the_home_lines_show_limits_and_applied_changes_for_14_days(tmp_path):
    cfg, rid, _real = advised(tmp_path)
    TS.apply(cfg, rid, "me")
    doc = TS.load(cfg)
    doc["findings"].append({"kind": "limit", "setting": "agent_slots", "machine": "local",
                            "reason": "usage limits held 1 items"})
    TS._save(cfg, doc)
    lines = TS.view(cfg)["lines"]
    assert [(line["kind"], line["actions"]) for line in lines] == \
        [("limit", []), ("applied", ["undo"])]
    assert lines[0]["text"] == "Agent slots: usage limits held 1 items."
    later = dt.datetime.now().astimezone() + dt.timedelta(days=15)
    assert [line["kind"] for line in TS.view(cfg, later)["lines"]] == ["limit"]


@pytest.mark.parametrize("text", ["{", "[]", '{"schema": "other"}'])
def test_an_unreadable_store_reads_as_empty(tmp_path, text):
    cfg = cfg_for(tmp_path)
    TS.path(cfg).write_text(text)
    assert TS.load(cfg)["records"] == {} and TS.view(cfg) == {"lines": [], "note": None}


def test_agent_slots_are_written_to_the_default_profile_and_take_effect(tmp_path):
    cfg = cfg_for(tmp_path)
    real = tmp_path / "dotfiles.yaml"
    doc = TS.load(cfg)
    doc["records"]["tn-0000000c"] = {"id": "tn-0000000c", "status": "open", "from": 2, "to": 3,
                                     "setting": "agent_slots", "machine": "local"}
    TS._save(cfg, doc)
    rec = TS.apply(cfg, "tn-0000000c", "me")
    assert yaml.safe_load(real.read_text())["agentic"]["profiles"] == {"balanced": {"slots": 3}}
    assert rec["created"] == ["agentic.profiles", "agentic.profiles.balanced"]
    assert TF.slot_values(TS.fresh(cfg))[("agent_slots", "local")] == 3
    TS.undo(cfg, "tn-0000000c", "me")
    assert real.read_text() == CONFIG
