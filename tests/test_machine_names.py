"""SPEC-0862: the main machine is shown by `machine_name`, and with one machine no place is named.
Stored values and JSON `local` keys and values stay."""
import json
import re
import socket
import subprocess

import click
import pytest

from test_agentic_dashboard import _campaign
from test_agentic_e2e import make_cfg, make_repo, run_cli, script
from test_agentic_queue import _apply, _gating, opened  # noqa: F401  (opened is a fixture)
from nightwright import config as CFG
from nightwright.agentic import cli_queue as CQ
from nightwright.agentic import gate_agent_tests as AT
from nightwright.agentic import gate_jobs as GJ
from nightwright.agentic import gates as G
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import schemas as SC
from nightwright.agentic import store as S
from nightwright.agentic import timeline as TL
from nightwright.agentic import workers as WK
from nightwright.agentic.dashboard import campaign as CP
from nightwright.cli import cli
from nightwright.tui import agentic_model as AM

pytestmark = pytest.mark.fast

LIMIT = {"ram_mb": 8192, "swap_mb": 2048}


def _register(cfg, *names, enabled=True):
    p = WK.path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": WK.SCHEMA, "workers": [
        {"name": n, "ssh": f"u@{n}", "slots": 4, "kinds": ["gate"], "nw": "nw", "enabled": enabled}
        for n in names]}))


@pytest.fixture
def cfg(tmp_path):
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
            "machine_name": "studio", "agentic": {}}


# ---- the setting and the rule ------------------------------------------------------------------

def test_machine_name_setting_and_its_fallbacks(monkeypatch):
    assert CFG.DEFAULT_CONFIG["machine_name"] is None
    monkeypatch.setattr(socket, "gethostname", lambda: "host7.lan.example")
    assert WK.machine_name({"machine_name": "  studio  "}) == "studio"
    for unset in ({}, {"machine_name": None}, {"machine_name": ""}, {"machine_name": "   "},
                  {"machine_name": 7}, {"machine_name": ["studio"]}):
        assert WK.machine_name(unset) == "host7", unset
    monkeypatch.setattr(socket, "gethostname", lambda: "")
    assert WK.machine_name({}) == "main"


@pytest.mark.parametrize("place", [None, "", "local"])
def test_one_machine_names_no_place(cfg, place):
    assert WK.shown_place(cfg, place) is None
    local_only = [{"type": "run.end"}, {"type": "run.end", "worker": "local"},
                  {"type": "gate", "placement": {"where": "local", "worker": None}},
                  {"type": "gate", "placement": "odd"}]
    assert WK.shown_place(cfg, place, local_only) is None
    assert WK.shown_place(cfg, "alpha") == "alpha"


@pytest.mark.parametrize("enabled", [True, False])
def test_a_registered_worker_names_the_main_machine(cfg, enabled):
    _register(cfg, "alpha", enabled=enabled)
    assert WK.shown_place(cfg, None) == WK.shown_place(cfg, "local") == "studio"
    assert WK.shown_place(cfg, "alpha") == "alpha"


@pytest.mark.parametrize("event", [
    {"type": "run.end", "worker": "gone"},
    {"type": "gate", "placement": {"where": "local", "worker": "gone"}}])
def test_a_record_naming_a_removed_worker_names_the_main_machine(cfg, event):
    assert WK.shown_place(cfg, None, [{"type": "note"}, event]) == "studio"


# ---- dashboard data and `nw queue watch` --------------------------------------------------------

def test_gate_pools_carry_the_name_and_are_absent_without_a_worker(cfg):
    occupancy = {"slots": 2, "held": [{"campaign": "C-1"}], "waiting": [], "workers": {}}
    assert Q._gate_pools_view(cfg, occupancy, ["C-1"]) is None
    _register(cfg, "alpha")
    view = Q._gate_pools_view(cfg, occupancy, ["C-1"])
    assert view["local"] == {"name": "studio", "slots": 2, "held": 1}
    assert view["campaigns"] == [{"campaign": "C-1", "where": "local"}]     # the stored value
    line = CQ._workers_line({"gate_pools": view}).plain
    assert "🏠 studio 1/2" in line and "local" not in line


# ---- the campaign timeline ----------------------------------------------------------------------

def _gate_event(seq, ok=True, **kw):
    return {"seq": seq, "ts": "2026-12-28T10:00:00+00:00", "type": "gate", "gate_seq": seq,
            "ok": ok, "duration_s": 60, "results": [{"name": "t", "ok": ok}], **kw}


LOCAL_PLACEMENT = {"where": "local", "reason": "transport", "detail": "boom"}


def _gate_rows(events, machine):
    doc = TL.story(events, machine=machine)
    return [ln["text"] for _, _, ln in TL.iter_lines(doc) if ln["kind"] == "gate"]


def test_timeline_gate_rows_with_one_and_several_machines():
    events = [_gate_event(1, placement=LOCAL_PLACEMENT), _gate_event(2, ok=False),
              _gate_event(3, worker="alpha")]
    one = _gate_rows(events[:2], None)
    assert one == ["Gate #1 — passed (1m)", "Gate #2 — FAILED after 1m (t)"]
    several = _gate_rows(events, "studio")
    assert several == ["Gate #1 on studio — passed (1m) · on studio: transport (boom)",
                       "Gate #2 on studio — FAILED after 1m (t)",
                       "Gate #3 on alpha — passed (1m)"]
    assert _gate_rows([_gate_event(4, worker="local")], "studio") == [
        "Gate #4 on studio — passed (1m)"]


@pytest.mark.parametrize("machine,tail", [("studio", " → ran on studio"), (None, "")])
def test_the_remote_gate_line_of_a_fallen_back_run(machine, tail):
    rg = {"gate_seq": 5, "worker": "alpha", "status": "fell_back", "stage": "bundle"}
    assert Q.remote_gate_line(rg, machine=machine) == (
        "remote gate #5 worker alpha failed (stage bundle)" + tail)


# ---- `nw campaign show`, the campaign page and the terminal app ----------------------------------

def _ev(cfg, cid, etype, payload):
    S.append_event(cfg, cid, etype, SC.with_defaults(etype, payload), by="runner")


def _run_end(cfg, cid, run_id, usd, **worker):
    _ev(cfg, cid, "run.end", {"run_id": run_id, "persona": "implementer", "status": "ok",
                              "cost_usd": usd, "charged_usd": usd, **worker})


@pytest.fixture
def shown(tmp_path):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    cfg["machine_name"] = "studio"
    cid = "SPEC-0001-20261228-aaaa"
    _campaign(cfg, repo, cid, "GATING")
    _ev(cfg, cid, "gate", {"gate_seq": 1, "ok": True, "duration_s": 60, "results": [],
                           "placement": LOCAL_PLACEMENT})
    _run_end(cfg, cid, "001-implementer", 1.5)
    return cfg, cid


def _show(cfg, cid, monkeypatch, *args):
    return run_cli(cfg, monkeypatch, ["campaign", "show", cid, *args]).output


def test_show_names_no_place_with_one_machine(shown, monkeypatch):
    cfg, cid = shown
    out = _show(cfg, cid, monkeypatch)
    assert "Gate #1 — passed" in out, out
    assert "cost by worker" not in out and "studio" not in out and "local:" not in out, out


@pytest.mark.parametrize("why", ["registered", "removed"])
def test_show_names_the_machines_with_several(shown, monkeypatch, why):
    cfg, cid = shown
    if why == "registered":
        _register(cfg, "alpha")
    else:                                       # one past run on a worker that is gone
        _run_end(cfg, cid, "002-implementer", 2, worker="gone")
    out = _show(cfg, cid, monkeypatch)
    assert "Gate #1 on studio — passed" in out and "· on studio: transport" in out, out
    cost = next(ln for ln in out.splitlines() if "cost by worker" in ln)
    assert "studio $1.50" in cost and "local" not in cost, cost


def test_show_json_keeps_the_stored_local_values(shown, monkeypatch):
    cfg, cid = shown
    _register(cfg, "alpha")
    doc = json.loads(_show(cfg, cid, monkeypatch, "--json"))
    assert doc["cost_by_worker"] == {"local": 1.5}
    gate = next(e for e in S.read_ledger(cfg, cid, types=["gate"]))
    assert gate["placement"]["where"] == "local"


def test_a_cost_line_with_a_worker_keeps_its_name(shown, monkeypatch):
    cfg, cid = shown
    _register(cfg, "alpha")
    _run_end(cfg, cid, "002-implementer", 2, worker="alpha")
    assert "cost by worker  alpha $2.00  studio $1.50" in _show(cfg, cid, monkeypatch)


@pytest.mark.parametrize("several", [False, True])
def test_the_campaign_page_and_the_terminal_app_name_the_machine(shown, several):
    cfg, cid = shown
    if several:
        _register(cfg, "alpha")
    row = "Gate #1 on studio — passed" if several else "Gate #1 — passed"
    page = CP.build(cfg, cid)
    app = AM.load_campaign(cfg, cid)
    for story in (page["story"], app.story):
        assert any(ln["text"].startswith(row) for _, _, ln in TL.iter_lines(story)), story
    for key in ("steps", "lines"):              # the time bar's preview and the step list
        texts = " ".join(x.get("text", x.get("line")) for x in page["facts"][key])
        assert row in texts, (key, texts)


# ---- park text, placement details, remote findings and notices ----------------------------------

def test_the_out_of_memory_park_text(cfg):
    st = {"last_gate": {"results": [{"name": "test", "ok": False, "required": True, "infra": "oom",
                                     "resources": {"limit": LIMIT}}]},
          "counters": {"oom_retries": 1}}
    several = Q.decide_gate_infra(st, place="studio").detail
    one = Q.decide_gate_infra(st).detail
    assert "ran out of memory on studio twice (limit: " in several
    assert "ran out of memory twice (limit: " in one
    for text in (one, several):
        assert "8.0 GB of RAM" in text and "agentic.local_memory_max" in text
        assert "this machine" not in text


@pytest.mark.parametrize("several", [False, True])
def test_the_queue_parks_with_the_machine_name(opened, several):
    cfg, cid, ctx = opened
    cfg["machine_name"] = "studio"
    if several:
        _register(cfg, "alpha")
    _gating(cfg, cid)

    def oom(seq):
        r = G.GateResult("test", True, False, None, False, 0.0, "", "", infra="oom",
                         resources={"limit": LIMIT})
        return G.GateRun(seq, False, (r,), "2026-11-10T00:00:00", 0.1)

    _apply(ctx, cfg, cid, "gate", gate_run=oom(1))
    _, st = _apply(ctx, cfg, cid, "gate", gate_run=oom(2))
    want = "ran out of memory on studio twice" if several else "ran out of memory twice"
    assert want in st["park"]["detail"], st["park"]["detail"]


def test_the_node_failure_detail_names_the_machine(opened):
    cfg, cid, ctx = opened
    cfg["machine_name"] = "studio"
    _gating(cfg, cid)
    r = G.GateResult("test", True, False, None, False, 0.0, "", "", infra="node_fail")
    for seq in (1, 2):
        _, st = _apply(ctx, cfg, cid, "gate", gate_run=G.GateRun(
            seq, False, (r,), "2026-11-10T00:00:00", 0.1, worker="alpha"))
    assert st["gate_local"]["detail"].endswith("twice; this run is on studio")


def _repo(tmp_path):
    repo = tmp_path / "wt"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    (repo / "new.txt").write_text("x")
    return repo


@pytest.mark.parametrize("project,title", [
    ({"remote_gates": False}, "the project sets remote_gates: false; gates run"),
    ({"gates": [{"name": "g", "remote": False}]}, "gate g sets remote: false; gates run"),
    ({}, "1 untracked file(s) in the worktree; gates run")])
def test_ineligible_titles(tmp_path, project, title):
    repo = _repo(tmp_path)
    assert RG.ineligible(project, repo, "studio")["title"] == f"{title} on studio"
    assert RG.ineligible(project, repo)["title"] == title


def test_ineligible_title_when_git_fails(tmp_path):
    assert RG.ineligible({}, tmp_path / "missing", "studio")["title"] == (
        "cannot list the worktree's untracked files; gates run on studio")


@pytest.mark.parametrize("refused", [False, True])
def test_the_recorded_finding_names_the_machine(cfg, tmp_path, monkeypatch, refused):
    _register(cfg, "alpha")
    repo = _repo(tmp_path)
    if refused:
        (repo / "new.txt").unlink()
        monkeypatch.setattr(RG, "header_refusal", lambda *a: "bad gate name")
    seen, why = [], {}
    monkeypatch.setattr(RG, "_record_ineligible", lambda c, cid, w: seen.append(w["title"]))
    state = {"id": "C-1", "repo": {"worktree": str(repo)}}
    assert RG.pools_for(cfg, {}, state, seq=1, why_out=why) is None
    assert seen == [why["ineligible"]] and seen[0].endswith("; gates run on studio"), seen
    assert ("would refuse" in seen[0]) == refused


def test_the_rejection_notice_and_the_rerun_error_name_the_machine():
    note = RG.rejection_notice("alpha", RG.RemoteFailure("validate", "no"), "studio")
    assert "running gates on studio. The worker" in note and "locally" not in note
    for frame, accept in (({"changed": None}, None), ({"changed": ["a"]}, None)):
        with pytest.raises(RG.RemoteFailure) as e:
            RG._check_changed(frame, accept, "studio")
        assert "re-running on studio" in e.value.error and "locally" not in e.value.error


# ---- `nw gate` help -----------------------------------------------------------------------------

def _help_texts(command, path):
    ctx = click.Context(command, info_name=path, terminal_width=200)
    yield path, command.get_help(ctx)
    if isinstance(command, click.Group):
        for name in command.list_commands(ctx):
            yield from _help_texts(command.get_command(ctx, name), f"{path} {name}")


NOT_SHOWN = r"\bbox|locally|this (computer|machine|host)|laptop"


def test_no_gate_help_says_box_or_locally():
    gate = cli.get_command(click.Context(cli), "gate")
    texts = dict(_help_texts(gate, "nw gate"))
    assert {"nw gate", "nw gate run", "nw gate test", "nw gate status"} <= set(texts)
    for path, text in texts.items():
        assert not re.search(NOT_SHOWN, " ".join(text.split()), re.I), (path, text)
    assert not re.search(NOT_SHOWN, AT.RUN_HERE, re.I), AT.RUN_HERE


@pytest.mark.parametrize("several", [False, True])
@pytest.mark.parametrize("flags", [{"cpus": 10 ** 6}, {"mem": "999999G"}, {"licenses": ("nope:1",)}],
                         ids=["cpus", "mem", "licenses"])
def test_the_adhoc_cap_errors(cfg, flags, several):
    if several:
        _register(cfg, "alpha")
    with pytest.raises(GJ.JobError) as e:
        GJ.adhoc_resources(cfg, **flags)
    said = e.value.message
    assert not re.search(NOT_SHOWN, said, re.I), said
    assert re.search(r"agentic\.gate_jobs\.adhoc\.\w+" + (" on studio$" if several else "$"), said), said
