"""SPEC-0309: `nw queue gate-slots` shows holders and waiters."""
import json
import os
import time

from click.testing import CliRunner

from nightwright.agentic import gate_slots as GS
from nightwright.cli import cli
import pytest

pytestmark = pytest.mark.fast


def test_gate_slots_cli_text_and_json(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path / "data"), "agentic": {"gates": {"slots": 1}}}
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    runner = CliRunner()
    with GS.acquire(cfg, "SPEC-1-held", poll_s=0.05):
        GS.slots_dir(cfg).mkdir(parents=True, exist_ok=True)
        (GS.slots_dir(cfg) / "waiting-SPEC-2-wait.json").write_text(json.dumps(
            {"campaign": "SPEC-2-wait", "pid": os.getpid(), "since": "2026-10-30T10:00:00-04:00"}))
        res = runner.invoke(cli, ["queue", "gate-slots", "--json"])
        assert res.exit_code == 0, res.output
        out = json.loads(res.output)
        assert out["schema"] == "nw.queue.gate_slots.v1" and out["slots"] == 1
        assert [h["campaign"] for h in out["held"]] == ["SPEC-1-held"]
        assert [w["campaign"] for w in out["waiting"]] == ["SPEC-2-wait"]
        res = runner.invoke(cli, ["queue", "gate-slots"])
        assert res.exit_code == 0, res.output
        assert "SPEC-1-held" in res.output and "SPEC-2-wait" in res.output
        assert "1/1 held" in res.output
    res = runner.invoke(cli, ["queue", "gate-slots"])
    assert "0/1 held" in res.output


def test_gate_slots_lists_waiters_in_rank_order_with_priority(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path / "data"), "agentic": {"gates": {"slots": 1}}}
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    d = GS.slots_dir(cfg)
    d.mkdir(parents=True)
    for cid, priority, queued_at in (("a-low", 4, 1.0), ("b-late", 2, 3.0), ("c-early", 2, 2.0)):
        (d / f"waiting-{cid}.json").write_text(json.dumps(
            {"campaign": cid, "pid": os.getpid(), "since": "2026-12-25T10:00:00+00:00",
             "priority": priority, "queued_at": queued_at, "pools": [None], "slots": [1],
             "seen": time.time(), "fresh_s": 600}))
    runner = CliRunner()
    res = runner.invoke(cli, ["queue", "gate-slots", "--json"])
    assert res.exit_code == 0, res.output
    assert [(w["campaign"], w["priority"]) for w in json.loads(res.output)["waiting"]] \
        == [("c-early", 2), ("b-late", 2), ("a-low", 4)]
    res = runner.invoke(cli, ["queue", "gate-slots"], env={"COLUMNS": "160"})
    assert res.exit_code == 0, res.output
    assert "pri" in res.output
    rows = [line for line in res.output.splitlines() if "waits" in line]
    assert [[c.strip() for c in row.split("│")[1:-1]][1:4:2] for row in rows] \
        == [["2", "c-early"], ["2", "b-late"], ["4", "a-low"]], res.output
