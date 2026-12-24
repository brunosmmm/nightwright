"""SPEC-0514: the sacct half, against the fake Slurm CLI in both accounting modes. Accounting
off (no storage, or SPEC-0643: a cluster `sacctmgr` does not list, the box today): no accounting
`sacct` call, no `--wckey`. On: `--wckey=<project>` on submit, the `slurm` block (State, Elapsed,
TotalCPU, MaxRSS folded over steps, NodeList, ExitCode) of a finished row in `nw worker poll`,
kept in the job dir, merged into the gate records and the job record on one poll, no retry."""
import json
import subprocess

import pytest

from nightwright.agentic import executor_slurm as ES
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import remote_jobs as RJ
from nightwright.agentic import worker_job as WJ
from slurm_fake import CLUSTER, SlurmFake

pytestmark = pytest.mark.fast

ROWS = ("100|COMPLETED|00:02:43|03:38.900|0|morais-Desktop|0:0",
        "100.batch|COMPLETED|00:02:43|03:38.900|143288K|morais-Desktop|0:0",
        "100.0|COMPLETED|00:02:40|03:30.000|1.5G|morais-Desktop|0:0")


@pytest.fixture
def fake(tmp_path, monkeypatch):
    f = SlurmFake(tmp_path / "slurm").install(monkeypatch)
    ES._ACCT_ON.clear()
    ES.forget()
    yield f
    f.close()
    ES._ACCT_ON.clear()
    ES.forget()


def _sett():
    return ES.settings({"agentic": {"slurm": {"cache_s": 0}}})


def _h(project="Meta-Tools"):
    payload = {"seq": 1, "gates": [], "resources": {"cpus": 1, "mem_mb": 1024, "licenses": {},
                                                    "time_s": 60, "gates": {}}}
    if project:
        payload["project"] = project
    return {"job_id": "J-1", "kind": "gate", "campaign": "C", "attempt": 0, "payload": payload}


def _argv(tmp_path):
    return ES.sbatch_argv({}, _sett(), tmp_path, _h(), ["nw"])[0]


def test_accounting_off_no_wckey_and_sacct_never_called(fake, tmp_path):
    assert not ES.accounting_on(_sett())
    assert not any(a.startswith("--wckey") for a in _argv(tmp_path))
    job = tmp_path / "job"
    job.mkdir()
    (job / "job.json").write_text(json.dumps({"slurm_job_id": 100}))
    assert WJ._acct_extra({}, job) == {}
    assert ES.accounting_for({}, job) is None
    assert fake.calls("sacct") == []


def _job(tmp_path, jid=100):
    job = tmp_path / "job"
    job.mkdir()
    (job / "job.json").write_text(json.dumps({"slurm_job_id": jid}))
    return job


def _assert_off(fake, tmp_path):
    assert not ES.accounting_on(_sett())
    assert not any(a.startswith("--wckey") for a in _argv(tmp_path))
    job = _job(tmp_path)
    assert WJ._acct_extra({}, job) == {}
    assert ES.accounting_for({}, job) is None
    assert fake.calls("sacct") == []


@pytest.mark.parametrize("listed", [(), ("other", "fake-cluster-2")])
def test_an_unregistered_cluster_is_accounting_off(fake, tmp_path, listed):
    fake.accounting()
    fake.clusters(*listed)
    _assert_off(fake, tmp_path)
    assert fake.calls("sacctmgr") == [["-n", "-P", "show", "cluster", "format=cluster"]]


def test_the_registered_cluster_is_matched_ignoring_case(fake, tmp_path):
    fake.accounting()
    fake.clusters("other", f"  {CLUSTER.upper()}  ")
    assert ES.accounting_on(_sett())
    assert "--wckey=Meta-Tools" in _argv(tmp_path)


def test_storage_none_never_asks_sacctmgr(fake):
    assert not ES.accounting_on(_sett())
    assert fake.calls("sacctmgr") == []


def test_no_cluster_name_is_off(fake, tmp_path):
    fake.accounting()
    fake.clusters(CLUSTER, own=None)
    _assert_off(fake, tmp_path)


@pytest.mark.parametrize("command", ["scontrol", "sacctmgr"])
def test_a_failing_probe_command_is_off(fake, tmp_path, command):
    fake.accounting()
    fake.fail(command, f"{command}: error: Connection refused")
    _assert_off(fake, tmp_path)


def test_a_missing_sacctmgr_is_off(fake):
    fake.accounting()
    (fake.bin / "sacctmgr").unlink()
    # `bin_dir`: the host's PATH (a box with Slurm has a real sacctmgr) is never searched
    assert not ES.accounting_on({**_sett(), "bin_dir": str(fake.bin)})
    assert fake.calls("scontrol") and fake.calls("sacctmgr") == []


def test_a_timed_out_sacctmgr_is_off(fake, tmp_path, monkeypatch):
    fake.accounting()
    real, cut = subprocess.run, []

    def run(argv, **kw):
        if argv[0].endswith("sacctmgr"):
            cut.append(kw["timeout"])
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        return real(argv, **kw)

    monkeypatch.setattr(ES.subprocess, "run", run)
    _assert_off(fake, tmp_path)
    assert cut == [ES.ACCT_PROBE_S]


@pytest.mark.parametrize("registered", [True, False])
def test_the_probe_is_cached(fake, registered):
    fake.accounting(registered=registered)
    assert ES.accounting_on(_sett()) is registered
    n = len(fake.calls())
    assert ES.accounting_on(_sett()) is registered and len(fake.calls()) == n


@pytest.mark.parametrize("configured, bound", [(30.0, 5.0), (2.5, 2.5), (0, 5.0)])
def test_accounting_calls_are_bounded(fake, monkeypatch, configured, bound):
    fake.accounting()
    real, seen = ES._run, []

    def run(sett, name, *args, **kw):
        seen.append((name, kw.get("timeout")))
        return real(sett, name, *args, **kw)

    monkeypatch.setattr(ES, "_run", run)
    # 0 (no bound configured) and 2.5 only change the number handed on, the fake answers at once
    sett = {**_sett(), "call_timeout_s": configured}
    assert ES.accounting_on(sett)
    ES.acct_block(sett, 100)
    assert seen == [("scontrol", bound), ("sacctmgr", bound), ("sacct", bound)]


@pytest.mark.parametrize("unfinished", ["PENDING", "REQUEUED", "RUNNING", "COMPLETING"])
def test_an_unfinished_row_is_neither_returned_nor_kept(fake, tmp_path, unfinished):
    fake.accounting()
    fake._edit(lambda st: st["jobs"].__setitem__("100", {
        "name": "J-1", "state": unfinished,
        "acct": [f"100|{unfinished}|00:00:01|00:00.100|0|morais-Desktop|0:0"]}))
    job = _job(tmp_path)
    assert ES.acct_block(_sett(), 100) is None
    assert WJ._acct_extra({}, job) == {"slurm_pending": True}
    assert not (job / ES.ACCT_FILE).exists()
    fake.acct(100, *ROWS)
    blk = WJ._acct_extra({}, job)["slurm"]
    assert blk["State"] == "COMPLETED"
    assert json.loads((job / ES.ACCT_FILE).read_text()) == blk


def test_accounting_on_submits_with_the_project_wckey(fake, tmp_path):
    fake.accounting()
    assert "--wckey=Meta-Tools" in _argv(tmp_path)
    argv = ES.sbatch_argv({}, _sett(), tmp_path, _h(None), ["nw"])[0]
    assert not any(a.startswith("--wckey") for a in argv)
    bad = ES.sbatch_argv({}, _sett(), tmp_path, _h("bad name;rm"), ["nw"])[0]
    assert not any(a.startswith("--wckey") for a in bad)


def test_acct_block_folds_steps_and_poll_reports_it(fake, tmp_path):
    fake.accounting()
    jid = 100
    fake._edit(lambda st: st["jobs"].__setitem__(str(jid), {"name": "J-1", "state": "COMPLETED",
                                                           "acct": list(ROWS)}))
    blk = ES.acct_block(_sett(), jid)
    assert blk == {"JobID": 100, "State": "COMPLETED", "Elapsed": "00:02:43",
                   "TotalCPU": "03:38.900", "MaxRSS": "1536M", "MaxRSS_mb": 1536.0,
                   "NodeList": "morais-Desktop", "ExitCode": "0:0"}
    job = tmp_path / "job"
    job.mkdir()
    (job / "job.json").write_text(json.dumps({"slurm_job_id": jid}))
    assert WJ._acct_extra({}, job) == {"slurm": blk}
    assert json.loads((job / ES.ACCT_FILE).read_text()) == blk
    n = len(fake.calls("sacct"))
    assert WJ._acct_extra({}, job) == {"slurm": blk} and len(fake.calls("sacct")) == n


def test_poll_says_pending_while_sacct_has_no_row(fake, tmp_path):
    fake.accounting()
    job = tmp_path / "job"
    job.mkdir()
    (job / "job.json").write_text(json.dumps({"slurm_job_id": 555}))
    assert WJ._acct_extra({}, job) == {"slurm_pending": True}


def test_a_local_job_asks_nothing(fake, tmp_path):
    fake.accounting()
    job = tmp_path / "job"
    job.mkdir()
    (job / "job.json").write_text("{}")
    assert WJ._acct_extra({}, job) == {} and fake.calls("sacct") == []


def _record(gates_dir, name, **extra):
    gates_dir.mkdir(parents=True, exist_ok=True)
    (gates_dir / f"001-{name}.json").write_text(json.dumps(
        {"name": name, "resources": {"request": {}, "used": {}}, **extra}))
    (gates_dir / f"001-{name}.report.json").write_text("{}")


def test_merge_slurm_stamps_every_gate_record(tmp_path):
    gd = tmp_path / "gates"
    _record(gd, "a")
    _record(gd, "b")
    (gd / "001-c.json").write_text(json.dumps({"name": "c"}))      # no resources: left alone
    RG.merge_slurm(gd, 1, (), {"State": "COMPLETED"})
    assert json.loads((gd / "001-a.json").read_text())["resources"]["slurm"] == \
        {"State": "COMPLETED"}
    assert "resources" not in json.loads((gd / "001-c.json").read_text())
    assert (gd / "001-a.report.json").read_text() == "{}"


def _one_poll(monkeypatch, answer):
    """`_poll_status` answers `answer`; any sleep fails the test."""
    seen, upd = [], []
    monkeypatch.setattr(RG, "_poll_status", lambda w, j: seen.append(j) or dict(answer))
    monkeypatch.setattr(RG.time, "sleep", lambda s: pytest.fail(f"slept {s} s"))
    monkeypatch.setattr(RJ, "update", lambda cfg, jid, **f: upd.append((jid, f)))
    return seen, upd


def test_accounting_merges_a_block_from_one_poll(tmp_path, monkeypatch):
    gd = tmp_path / "gates"
    _record(gd, "a")
    seen, upd = _one_poll(monkeypatch, {"slurm": {"State": "COMPLETED", "MaxRSS": "9M"}})
    blk = RG.accounting({}, {"name": "w"}, "J-1", {"slurm_job_id": 100}, gd, 1, ())
    assert blk["MaxRSS"] == "9M"
    assert seen == ["J-1"]
    assert upd == [("J-1", {"slurm": blk})]
    assert json.loads((gd / "001-a.json").read_text())["resources"]["slurm"] == blk


@pytest.mark.parametrize("answer", [{"slurm_pending": True}, {}])
def test_accounting_never_waits_for_a_missing_block(tmp_path, monkeypatch, answer):
    gd = tmp_path / "gates"
    _record(gd, "a")
    seen, upd = _one_poll(monkeypatch, answer)
    assert RG.accounting({}, {}, "J", {"slurm_job_id": 1}, gd, 1, ()) is None
    assert seen == ["J"] and upd == []
    assert "slurm" not in json.loads((gd / "001-a.json").read_text())["resources"]


def test_accounting_skips_local_jobs(tmp_path, monkeypatch):
    seen, _ = _one_poll(monkeypatch, {})
    assert RG.accounting({}, {}, "J", {"ok": True}, tmp_path, 1, ()) is None and seen == []
