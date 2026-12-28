"""SPEC-0833: `nw workers gc` and the free disk in `nw workers list` / `check`. Offline: the
record's `ssh_argv` is a stub that either runs the real forced command (`nw worker ssh-command`)
against a temporary worker data dir (`real`) or answers a canned scenario from `$FAKE_STATE`."""
import datetime as dt
import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright.agentic import worker as W
from nightwright.agentic import workers as WK
from nightwright.agentic import workers_update as WU
from nightwright.cli import cli
from nightwright.console import console

from test_remote_gates import _short_runtime_dir  # noqa: F401  (autouse fixture)

pytestmark = pytest.mark.fast

FAKE_SSH = f"""#!{sys.executable}
import json, os, sys, time
S = os.environ["FAKE_STATE"]
args = sys.argv[1:]
null = os.stat(os.devnull).st_rdev == os.fstat(0).st_rdev
open(S + "/calls", "a").write(json.dumps({{"argv": args, "null_stdin": null}}) + "\\n")
scn = json.load(open(S + "/scenario"))
if "worker" not in args:            # the forced-command probe of an `identity` record
    print("refused: only nw worker", file=sys.stderr)
    sys.exit(2)
words = args[args.index("worker") - 1:]
if scn["mode"] == "real":
    env = {{k: v for k, v in os.environ.items() if not k.startswith("NW_")}}
    env.update(NW_DATA_DIR=scn["data"], NW_CONFIG_DIR=scn["conf"],
               SSH_ORIGINAL_COMMAND=" ".join(words))
    os.execve(sys.executable, [sys.executable, "-m", "nightwright", "worker", "ssh-command"], env)
if words[2] == "info":
    if scn.get("info_fails"):
        sys.exit(255)
    print(json.dumps(scn["info"]))
    sys.exit(0)
if scn["mode"] == "hang":
    time.sleep(60)
sys.stdout.write(scn.get("out", ""))
sys.stderr.write(scn.get("err", ""))
sys.exit(scn.get("rc", 0))
"""

CLEAN = {"jobs_removed": ["a", "b", "c"], "refs_removed": 4, "pruned": ["r1", "r2"],
         "errors": [], "deps_removed": ["d"]}
INFO = {"protocol": "nw.job.v1", "git": "git", "version": "0", "features": ["async"],
        "free_bytes": 10 * 2**30}


@pytest.fixture
def world(tmp_path, monkeypatch):
    st = tmp_path / "state"
    st.mkdir()
    ssh = tmp_path / "ssh"
    ssh.write_text(FAKE_SSH)
    ssh.chmod(ssh.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_STATE", str(st))
    cfg = {"data_dir": str(tmp_path / "data"), "agentic": {}}
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.setattr(console, "_width", 200)

    class World:
        def register(self, **over):
            rec = {"name": "box", "ssh": "nw@box", "slots": 1, "nw": "/b/nw",
                   "ssh_argv": [str(ssh)], **over}
            p = WK.path(cfg)
            assert str(tmp_path) in str(p)      # never the user's real registry
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"schema": WK.SCHEMA, "workers": [rec]}))

        def scenario(self, mode="record", record=None, **kw):
            kw.setdefault("info", INFO)
            if record is not None or mode == "record":
                kw.setdefault("out", json.dumps(record or CLEAN) + "\n")
            (st / "scenario").write_text(json.dumps({"mode": mode, **kw}))

        def calls(self):
            f = st / "calls"
            return [json.loads(ln) for ln in f.read_text().splitlines()] if f.exists() else []

        def rec(self):
            return WK.read_strict(cfg)[0]

        def run(self, *args):
            return CliRunner().invoke(cli, ["workers", *args])

    w = World()
    w.cfg, w.tmp = cfg, tmp_path
    w.register()
    w.scenario()
    return w


def _gc_calls(world):
    return [c["argv"] for c in world.calls() if "gc" in c["argv"]]


def _json(result):
    return json.loads(result.output)


# ---- the command ------------------------------------------------------------------------------

def _worker_dirs(world):
    data, conf = world.tmp / "wdata", world.tmp / "wconf"
    conf.mkdir()
    jobs = W.jobs_dir({"data_dir": str(data)})
    old, new = jobs / "old-job", jobs / "new-job"
    for j in (old, new):
        j.mkdir(parents=True)
        (j / "result.json").write_text("{}")
        (j / "job.lock").touch()                    # as a real job dir: creating it ages anew
    then = time.time() - 3 * 86400
    os.utime(old, (then, then))
    world.scenario("real", data=str(data), conf=str(conf))
    return old, new


def test_real_forced_command_runs_gc_and_refreshes_info(world):
    old, new = _worker_dirs(world)
    r = world.run("gc", "box")
    assert r.exit_code == 0, r.output
    assert not old.exists() and new.exists()        # the worker's default keep-days (2)
    assert "box: removed 1 job dir(s), 0 ref(s), 0 dependency entries; pruned 0 repo cache(s)" \
        in r.output
    assert "GiB free" in r.output and "unknown" not in r.output
    assert _gc_calls(world) == [["nw@box", "/b/nw", "worker", "gc"]]
    assert world.calls()[0]["null_stdin"] is True
    stored = world.rec()
    assert stored["info"]["free_bytes"] > 0 and WK._parse_ts(stored["info_at"])


def test_real_forced_command_takes_keep_days_and_json(world):
    old, new = _worker_dirs(world)
    r = world.run("gc", "box", "--keep-days", "0", "--json")
    assert r.exit_code == 0, r.output
    assert not old.exists() and not new.exists()
    out = _json(r)
    assert set(out) == {"schema", "name", "ok", "record", "free_bytes", "error"}
    assert out["schema"] == "nw.workers.gc.v1" and out["name"] == "box" and out["ok"] is True
    assert out["error"] is None and sorted(out["record"]["jobs_removed"]) == ["new-job", "old-job"]
    assert out["free_bytes"] == world.rec()["info"]["free_bytes"]
    assert _gc_calls(world) == [["nw@box", "/b/nw", "worker", "gc", "--keep-days", "0"]]


def test_argv_honors_identity_and_both_shapes_pass_the_grammar(world):
    key = str(world.tmp / "key")
    world.register(identity=key)
    assert world.run("gc", "box").exit_code == 0
    assert world.run("gc", "box", "--keep-days", "7").exit_code == 0
    plain, kept = _gc_calls(world)
    head = ["-i", key, "-o", "IdentitiesOnly=yes", "nw@box"]
    assert plain == head + ["/b/nw", "worker", "gc"]
    assert kept == head + ["/b/nw", "worker", "gc", "--keep-days", "7"]
    for argv in (plain, kept):
        words = argv[len(head):]
        assert W.check_ssh_command(" ".join(words)) == words[2:]
    assert WK.GC_TIMEOUT_S == 600


def test_text_output_counts(world):
    r = world.run("gc", "box")
    assert r.exit_code == 0, r.output
    assert "removed 3 job dir(s), 4 ref(s), 1 dependency entries; pruned 2 repo cache(s)" \
        in r.output
    assert "10.0 GiB free" in r.output


def test_record_with_errors_is_printed_and_exits_1(world):
    bad = {**CLEAN, "errors": [{"repo": "r9", "error": "broken cache"}]}
    world.scenario(record=bad, rc=1)
    r = world.run("gc", "box")
    assert r.exit_code == 1
    assert "removed 3 job dir(s)" in r.output and "repo: r9, error: broken cache" in r.output
    assert "10.0 GiB free" in r.output and "gc failed" not in r.output
    r = world.run("gc", "box", "--json")
    out = _json(r)
    assert r.exit_code == 1 and out["ok"] is False and out["record"] == bad
    assert out["free_bytes"] == 10 * 2**30


@pytest.mark.parametrize("scenario,message", [
    (dict(mode="canned", rc=255, err="ssh: no route\n"), "ssh failed (exit 255): ssh: no route"),
    (dict(mode="canned", rc=2, err="refused: nope\n"), "ssh failed (exit 2): refused: nope"),
    (dict(mode="canned", out="hello\n{}\n"), "unreadable output"),
    (dict(mode="hang"), "ssh timed out"),
])
def test_no_record_exits_1(world, monkeypatch, scenario, message):
    if scenario["mode"] == "hang":
        monkeypatch.setattr(WK, "GC_TIMEOUT_S", 0.5)
    world.scenario(**scenario)
    r = world.run("gc", "box", "--json")
    out = _json(r)
    assert r.exit_code == 1 and out["ok"] is False
    assert out["record"] is None and out["free_bytes"] is None and message in out["error"]
    assert len(world.calls()) == 1                  # no probe without an answer
    r = world.run("gc", "box")
    assert r.exit_code == 1 and f"box: gc failed: {out['error']}" in r.output
    assert "GiB free" not in r.output


def test_clean_record_with_a_failed_ssh_exit_exits_1(world):
    world.scenario(record=CLEAN, rc=255)
    r = world.run("gc", "box", "--json")
    out = _json(r)
    assert r.exit_code == 1 and out["record"] == CLEAN and "exit 255" in out["error"]


def test_ssh_that_cannot_start_and_unusable_socket_dir(world, monkeypatch):
    world.register(ssh_argv=[str(world.tmp / "missing")])
    r = world.run("gc", "box")
    assert r.exit_code == 1 and "ssh failed to start" in r.output

    def boom(cfg, w):
        raise OSError("read-only")
    monkeypatch.setattr(WK, "ensure_record_ssh_dir", boom)
    r = world.run("gc", "box")
    assert r.exit_code == 1 and "ssh socket directory unusable: read-only" in r.output


def test_unknown_worker_and_negative_keep_days(world):
    r = world.run("gc", "nobox")
    assert r.exit_code == 1 and "no worker named 'nobox'" in r.output
    assert world.run("gc", "box", "--keep-days", "-1").exit_code == 2
    assert world.calls() == []


def test_failed_probe_shows_unknown_and_keeps_exit_0(world, monkeypatch):
    world.scenario(info_fails=True)
    r = world.run("gc", "box")
    assert r.exit_code == 0, r.output
    assert "removed 3 job dir(s)" in r.output and "free disk unknown" in r.output
    out = _json(world.run("gc", "box", "--json"))
    assert out["ok"] is True and out["free_bytes"] is None

    def raising(cfg, rec, **kw):
        raise OSError("boom")
    monkeypatch.setattr(WK, "check", raising)
    r = world.run("gc", "box")
    assert r.exit_code == 0 and "free disk unknown" in r.output


def test_worker_states_are_unchanged(world):
    until = (dt.datetime.now().astimezone() + dt.timedelta(hours=1)).isoformat(timespec="seconds")
    states = {"enabled": False, "draining": True, "cooldown_until": until}
    world.register(**states)
    assert world.run("gc", "box").exit_code == 0
    assert _gc_calls(world)                         # it ran for a disabled, cooling worker
    assert {k: world.rec()[k] for k in states} == states


# ---- free disk in list and check --------------------------------------------------------------

def _row(world):
    r = world.run("list")
    assert r.exit_code == 0, r.output
    line = next(ln for ln in r.output.splitlines() if "nw@box" in ln)
    return r.output, line.rstrip(" │|")


def test_list_shows_cached_free_disk_and_age_without_probing(world):
    at = (dt.datetime.now().astimezone() - dt.timedelta(hours=3, minutes=5)).isoformat(
        timespec="seconds")
    world.register(info={"free_bytes": int(4.9 * 2**30)}, info_at=at)
    out, line = _row(world)
    assert "cpus load mem free" in out and line.endswith("- - - 4.9G 3h")
    row = _json(world.run("list", "--json"))["workers"][0]
    assert row["free_bytes"] == int(4.9 * 2**30) and row["info_at"] == at
    assert world.calls() == []


@pytest.mark.parametrize("over,cell,free", [
    ({"info": {"free_bytes": 2**30}}, "1.0G", 2**30),                   # no info_at
    ({"info": {"free_bytes": 2**30}, "info_at": "junk"}, "1.0G", 2**30),
    ({"info": {"free_bytes": 0}}, "0.0G", 0),
    ({}, "-", None),                                                    # never checked
    ({"info": {}}, "-", None),
    ({"info": {"free_bytes": "lots"}}, "-", None),
])
def test_list_free_disk_without_age_or_value(world, over, cell, free):
    world.register(**over)
    _, line = _row(world)
    assert line.endswith(f"- - - {cell}")
    row = _json(world.run("list", "--json"))["workers"][0]
    assert row["free_bytes"] == free and row["info_at"] == over.get("info_at")


def test_check_prints_free_disk_and_stamps_info_at(world):
    r = world.run("check", "box")
    assert r.exit_code == 0, r.output
    assert "disk: 10.0 GiB free" in r.output
    assert WK._parse_ts(world.rec()["info_at"])
    world.scenario(info={k: v for k, v in INFO.items() if k != "free_bytes"})
    r = world.run("check", "box")
    assert r.exit_code == 0 and "GiB free" not in r.output


def test_add_stamps_info_at(world):
    p = WK.path(world.cfg)
    p.write_text(json.dumps({"schema": WK.SCHEMA, "workers": []}))
    real = WK.check

    def check(cfg, rec, **kw):
        return real(cfg, {**rec, "ssh_argv": [str(world.tmp / "ssh")]}, **kw)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(WK, "check", check)
        r = world.run("add", "new", "--ssh", "nw@box")
    assert r.exit_code == 0, r.output
    assert world.rec()["info"]["free_bytes"] == 10 * 2**30 and WK._parse_ts(world.rec()["info_at"])


def test_update_preflight_names_the_coordinator_command(world, monkeypatch):
    plan = WU.Plan("box", [], "w.whl", 100 * 2**20, "s", "b", b"", False)
    monkeypatch.setattr(WK, "check", lambda cfg, rec: {"info": {"free_bytes": 1}})
    with pytest.raises(WU.UpdateError, match=r"\(nw workers gc box, finished jobs\)"):
        WU._preflight(world.cfg, {}, plan)


def test_reference_documents_the_command():
    ref = Path(__file__).resolve().parents[1] / "docs/product/reference/index.md"
    row = next(ln for ln in ref.read_text().splitlines() if ln.startswith("| `workers` |"))
    assert "`gc NAME [--keep-days N] [--json]` runs `nw worker gc`" in row
    assert "free disk" in row and "runs one default `gc` before a new job" in row
