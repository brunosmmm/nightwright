"""SPEC-0974: `nw system suggest` and its apply, undo and dismiss."""
import json

import click
import pytest

from nightwright import completion as C
from nightwright.agentic import conductor_role as CR
from nightwright.agentic import tuning_store as TS
from test_agentic_e2e import run_cli
from tuning_world import CONFIG, cfg_for, record_use

pytestmark = pytest.mark.fast


@pytest.fixture
def cfg(tmp_path):
    cfg = cfg_for(tmp_path)
    record_use(cfg)
    return cfg


def nw(cfg, monkeypatch, *args):
    return run_cli(cfg, monkeypatch, ["system", "suggest", *args])


def test_suggest_apply_and_undo(cfg, tmp_path, monkeypatch):
    out = nw(cfg, monkeypatch)
    assert out.exit_code == 0, out.output
    rid, = TS.load(cfg)["records"]                     # the dashboard shows what was printed
    assert f"{rid}  Test slots: 2 to 3." in out.output and "evidence:" in out.output
    assert "agent slots: not enough data: 0 of 5 days" in out.output
    assert TS.view(cfg)["lines"][0]["id"] == rid
    assert (tmp_path / "dotfiles.yaml").read_text() == CONFIG
    doc = json.loads(nw(cfg, monkeypatch, "--json").output)
    assert doc["schema"] == "nw.tuning.v1" and doc["applied"] == []
    assert [f["id"] for f in doc["findings"] if f["kind"] == "recommend"] == [rid]

    assert nw(cfg, monkeypatch, "apply", rid).exit_code != 0             # --by is required
    out = nw(cfg, monkeypatch, "apply", rid, "--by", "me")
    assert out.exit_code == 0 and f"{rid} applied: test slots is 3" in out.output, out.output
    assert "slots: 3    # two" in (tmp_path / "dotfiles.yaml").read_text()
    out = nw(cfg, monkeypatch)
    assert f"{rid}  test slots applied" in out.output and "2 to 3; checked 7 days" in out.output
    out = nw(cfg, monkeypatch, "undo", rid, "--by", "me")
    assert out.exit_code == 0 and f"{rid} undone: test slots is 2" in out.output
    assert (tmp_path / "dotfiles.yaml").read_text() == CONFIG
    out = nw(cfg, monkeypatch, "undo", rid, "--by", "me")
    assert out.exit_code == 1 and "undone, not applied" in out.output


def test_dismiss(cfg, tmp_path, monkeypatch):
    nw(cfg, monkeypatch)
    rid, = TS.load(cfg)["records"]
    out = nw(cfg, monkeypatch, "dismiss", rid, "--by", "me")
    assert out.exit_code == 0 and "dismissed" in out.output
    assert "dismissed until" in nw(cfg, monkeypatch).output
    assert (tmp_path / "dotfiles.yaml").read_text() == CONFIG


@pytest.mark.parametrize("verb", ["apply", "undo", "dismiss"])
def test_a_former_conductor_cannot_change_a_setting(cfg, tmp_path, monkeypatch, verb):
    nw(cfg, monkeypatch)
    rid, = TS.load(cfg)["records"]
    if verb == "undo":
        TS.apply(cfg, rid, "me")
    for key in (*CR.AGENT_VARS, *CR.SESSION_VARS, "HERDR_ENV", "HERDR_PANE_ID", "CLAUDE_PID"):
        monkeypatch.delenv(key, raising=False)
    for sid in ("old", "new"):
        CR.take(cfg, {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": sid})
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "old")
    before = (tmp_path / "dotfiles.yaml").read_text(), TS.path(cfg).read_bytes()
    out = nw(cfg, monkeypatch, verb, rid, "--by", "me")
    assert out.exit_code == 1 and "refused: the conductor role" in out.output, out.output
    assert ((tmp_path / "dotfiles.yaml").read_text(), TS.path(cfg).read_bytes()) == before


def completed(cfg, verb, typed=""):
    ctx = click.Context(click.Command(verb), info_name=verb, obj=cfg)
    return [c.value for c in C.complete_tuning_id(ctx, None, typed)]


def test_the_id_completes_with_what_the_command_may_act_on(cfg, monkeypatch):
    monkeypatch.setattr(C, "_cfg_from_ctx", lambda ctx: cfg)
    assert completed(cfg, "apply") == []                     # nothing computed yet
    nw(cfg, monkeypatch)
    rid, = TS.load(cfg)["records"]
    assert completed(cfg, "apply") == completed(cfg, "dismiss") == [rid]
    assert completed(cfg, "undo") == [] and completed(cfg, "apply", "zz") == []
    TS.apply(cfg, rid, "me")
    assert completed(cfg, "undo") == [rid] and completed(cfg, "apply") == []
