"""SPEC-1003: a gate's pictures come back from a worker with its result (the loopback worker)."""
import pytest
from click.testing import CliRunner

from nightwright.agentic import attachments as ATT
from nightwright.agentic import gates as G
from nightwright.cli import cli
from remote_support import CID, _gate
from test_remote_gates import _short_runtime_dir  # noqa: F401  (autouse fixture)
from test_remote_gates import remote, world  # noqa: F401  (fixtures)

pytestmark = pytest.mark.remote

SHOT = b"\x89PNG\r\n\x1a\nworker"
DRAW = r"""printf '\211PNG\r\n\032\nworker' > "$NW_GATE_PICTURES/ui.png" """
ON_WORKER = 'case "$NW_DATA_DIR" in *wdata*) ' + DRAW + ';; esac; echo ok'


def _records(w):
    return [r for r in ATT.read_index(ATT.project_dir(w.cfg, "demo"))
            if r.get("owner") == "gate"]


def test_a_campaign_gates_picture_from_the_worker_is_stored(world, remote):
    world.project["gates"] = [_gate("ui", ON_WORKER)]
    run = G.run_all(world.project, world.state, world.cfg, seq=1)
    assert run.worker == "box" and run.ok
    (rec,) = _records(world)
    assert (rec["source"], rec["run_id"], rec["head"]) == (f"{CID}/gate-001-ui", "gate-001",
                                                           world.head)
    (f,) = rec["files"]
    assert f["name"] == "ui.png"
    assert (ATT.project_dir(world.cfg, "demo") / f"{f['sha256']}.png").read_bytes() == SHOT
    assert not (world.gates_dir / "pictures").exists()
    assert not world.ledger(["finding", "worker_failed"])


def test_a_local_re_run_keeps_none_of_the_workers_pictures(world, remote):
    world.project["gates"] = [_gate("ui", ON_WORKER)]
    remote.register(ssh=remote.variants["garble"])
    run = G.run_all(world.project, world.state, world.cfg, seq=1)
    assert run.worker is None and run.ok
    (sent,) = [f for f in remote.frames() if f["type"] == "gate"]
    assert [p["name"] for p in sent["pictures"]] == ["ui.png"]     # it had arrived
    assert world.ledger(["worker_failed"])
    assert _records(world) == [] and not (world.gates_dir / "pictures").exists()


def test_gate_run_keeps_the_picture_in_the_job_folder_and_prints_it(world, remote, monkeypatch):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: world.cfg)
    cmd = DRAW + "; printf no > \"$NW_GATE_PICTURES/bad.png\""
    r = CliRunner().invoke(cli, ["gate", "run", "--worktree", str(world.repo), "--cmd", cmd],
                           catch_exceptions=False)
    assert r.exit_code == 0, r.output
    (folder,) = [ln for ln in r.output.splitlines() if ln.startswith("pictures: ")]
    (refused,) = [ln for ln in r.output.splitlines() if ln.startswith("pictures refused: ")]
    folder, refused = (ln.split(": ", 1)[1] for ln in (folder, refused))
    assert folder.endswith("gates/pictures/001-cmd-1")
    with open(f"{folder}/ui.png", "rb") as f:
        assert f.read() == SHOT
    with open(refused) as f:
        assert f.read() == "bad.png: not a PNG or JPEG file\n"
    assert not ATT.store_root(world.cfg).exists()
