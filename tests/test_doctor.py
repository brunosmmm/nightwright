"""SPEC-0349: `nw doctor`, a read-only, offline install health check (`nw.doctor.v1`)."""
import datetime as dt
import json
import os
import socket
import subprocess
from pathlib import Path

import jsonschema
import pytest
from click.testing import CliRunner

from nightwright import completion as C
from nightwright import doctor as D
from nightwright import skills as SK
from nightwright.agentic import conductor_cost as CC
from nightwright.agentic import launch as L
from nightwright.agentic import lease as LS
from nightwright.agentic import profiles as PR
from nightwright.agentic import store
from nightwright.cli import cli
from nightwright.config import load_config

pytestmark = pytest.mark.fast

PRICE = {"input": 3.0, "output": 15.0}
GATES = ("gates:\n  - {name: lint, cmd: 'true', when: loop}\n"
         "  - {name: test, cmd: 'true', when: close}\n")
def project_yaml(name):
    return f"schema: nw.project.v1\nproject: {name}\n" + GATES


def _proc(cmd, code=0, out=""):
    return subprocess.CompletedProcess(cmd, code, stdout=out, stderr="")


class Tools:
    """A fake PATH: `which` answers from `paths`; `run` answers `--version` and `auth token`."""

    def __init__(self, names=("uv", "git", "claude", "gh", "nw"), token=True):
        self.paths = {n: f"/fake/bin/{n}" for n in names}
        self.token = token
        self.hang = set()
        self.calls = []

    def which(self, name):
        return self.paths.get(name)

    def run(self, cmd, **kw):
        self.calls.append(cmd)
        name = Path(cmd[0]).name
        if name in self.hang:
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
        if cmd[1:] == ["--version"]:
            return _proc(cmd, out=f"{name} 1.0\nmore\n")
        if cmd[1:] == ["auth", "token"]:
            return _proc(cmd, 0 if self.token else 1, "tok" if self.token else "")
        raise AssertionError(f"unexpected command {cmd}")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A temporary HOME / XDG / NW_* tree plus a minimal nightwright checkout with one skill."""
    h = tmp_path / "home"
    for sub in ("", ".config", ".local/share", ".cache"):
        (h / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(h / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(h / ".local/share"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(h / ".cache"))
    monkeypatch.setenv("NW_CONFIG_DIR", str(h / ".config/nightwright"))
    monkeypatch.setenv("NW_DATA_DIR", str(h / ".local/share/nightwright"))
    monkeypatch.setenv("NW_CACHE_DIR", str(h / ".cache/nightwright"))
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    (h / ".config/nightwright").mkdir()
    co = tmp_path / "checkout"
    (co / "src" / "nightwright").mkdir(parents=True)
    (co / "pyproject.toml").write_text("[project]\nname='x'\n")
    (co / "skills" / "nw-demo").mkdir(parents=True)
    (co / "skills" / "nw-demo" / "SKILL.md").write_text("demo\n")
    return h


def write_config(home, extra="", *, timezone=True, prices=True):
    text = f"nw_checkout: {home.parent / 'checkout'}\n"
    text += f"org_ideas_file: {home / 'ideas.org'}\n"
    text += f"specs_dir: {home.parent / 'specs'}\n"          # SPEC-0079: never the live docs/specs
    text += "develops_nw: true\n"                          # SPEC-0861: nw's own project is checked
    if timezone:
        text += "timezone: Europe/Lisbon\n"
    if prices:
        text += "agentic:\n  conductor:\n    prices:\n      claude-: {input: 3.0, output: 15.0}\n"
    text += extra
    (home / ".config/nightwright/config.yaml").write_text(text)
    return load_config()


def by_id(checks):
    return {c["id"]: c for c in checks}


def status(checks, id):
    return by_id(checks)[id]["status"]


# ---- tools ---------------------------------------------------------------------------------

def test_tools_present_missing_and_hanging():
    t = Tools()
    c = D.check_tool("uv", which=t.which, run_cmd=t.run)
    assert c["status"] == "ok" and c["summary"] == "uv 1.0" and c["fix"] is None
    del t.paths["git"]
    c = D.check_tool("git", which=t.which, run_cmd=t.run)
    assert c["status"] == "fail" and "not on PATH" in c["summary"] and c["fix"]
    t.hang.add("claude")
    c = D.check_tool("claude", which=t.which, run_cmd=t.run)
    assert c["status"] == "fail" and "over 5 s" in c["summary"]


def test_tool_version_exit_nonzero_fails():
    c = D.check_tool("uv", which=lambda n: "/x/uv", run_cmd=lambda cmd, **k: _proc(cmd, 2))
    assert c["status"] == "fail" and "exited 2" in c["summary"]


def test_gh_missing_is_warn():
    t = Tools(names=())
    assert D.check_gh(which=t.which, run_cmd=t.run)["status"] == "warn"
    t = Tools()
    assert D.check_gh(which=t.which, run_cmd=t.run)["status"] == "ok"


def test_gh_auth_skip_ok_and_fail():
    t = Tools(token=False)
    assert D.check_gh_auth([], which=t.which, run_cmd=t.run)["status"] == "skip"
    assert t.calls == []
    c = D.check_gh_auth(["Foo"], which=t.which, run_cmd=t.run)
    assert c["status"] == "fail" and "Foo" in c["summary"] and c["fix"] == "gh auth login"
    assert t.calls == [["/fake/bin/gh", "auth", "token"]]
    assert D.check_gh_auth(["Foo"], which=Tools().which, run_cmd=Tools().run)["status"] == "ok"
    assert D.check_gh_auth(["Foo"], which=Tools(names=()).which, run_cmd=t.run)["status"] == "fail"


def test_gh_auth_through_run_follows_pr_policy(home, tmp_path):
    repo = tmp_path / "foo"
    (repo / ".nw").mkdir(parents=True)
    (repo / ".nw" / "project.yaml").write_text(project_yaml("Foo"))
    cfg = write_config(home, f"outbox_targets:\n  Foo: {{repo_path: {repo}}}\n")
    t = Tools(token=False)
    assert status(D.run(cfg, which=t.which, run_cmd=t.run), "tools.gh_auth") == "skip"
    (repo / ".nw" / "project.yaml").write_text(project_yaml("Foo")
                                              + "merge: {policy: pr}\n")
    assert status(D.run(cfg, which=t.which, run_cmd=t.run), "tools.gh_auth") == "fail"


# ---- install / config ----------------------------------------------------------------------

def test_nw_on_path_same_different_missing(tmp_path):
    nw = tmp_path / "bin" / "nw"
    nw.parent.mkdir()
    nw.write_text("")
    other = tmp_path / "other-nw"
    other.write_text("")
    c = D.check_nw_on_path(which=lambda n: str(nw), entry_points=[nw])
    assert c["status"] == "ok"
    c = D.check_nw_on_path(which=lambda n: str(other), entry_points=[nw])
    assert c["status"] == "warn" and str(other) in c["detail"] and str(nw) in c["detail"]
    assert D.check_nw_on_path(which=lambda n: None, entry_points=[nw])["status"] == "fail"


def test_checkout_resolved_unset_invalid(home, monkeypatch, tmp_path):
    from nightwright import rules
    c = D.check_checkout({"nw_checkout": str(tmp_path / "checkout")})
    assert c["status"] == "ok" and "nw_checkout" in c["detail"]
    c = D.check_checkout({})
    assert c["status"] == "ok" and "editable" in c["detail"]          # this test runs from a checkout
    monkeypatch.setattr(rules, "discover_nw_checkout", lambda: None)
    c = D.check_checkout({})
    assert c["status"] == "warn" and c["fix"] == rules.CHECKOUT_HINT
    c = D.check_checkout({"nw_checkout": str(tmp_path / "nope")})
    assert c["status"] == "fail" and "not a nightwright checkout" in c["detail"]


def test_config_parse_absent_valid_malformed(home):
    path = home / ".config/nightwright/config.yaml"
    assert D.check_config_parse(None, path=path)["status"] == "warn"
    path.write_text("timezone: UTC\n")
    assert D.check_config_parse(None, path=path)["status"] == "ok"
    c = D.check_config_parse("ScannerError: bad", path=path)
    assert c["status"] == "fail" and c["detail"] == "ScannerError: bad"


def test_config_bad_timezone_fails_through_cli(home):
    (home / ".config/nightwright/config.yaml").write_text("timezone: Mars/Olympus\n")
    r = CliRunner().invoke(cli, ["doctor", "--json"])
    assert r.exit_code == 1, r.output
    c = by_id(json.loads(r.output)["checks"])["config.parse"]
    assert c["status"] == "fail" and "Mars/Olympus" in c["detail"], r.output


def test_timezone_set_absent_and_no_config(home, monkeypatch):
    path = home / ".config/nightwright/config.yaml"
    path.write_text("timezone: UTC\n")
    assert D.check_timezone({}, path=path)["status"] == "ok"
    path.write_text("work_root: ~/w\n")
    monkeypatch.setattr("nightwright.config.system_timezone", lambda: None)
    c = D.check_timezone({"timezone": "UTC"}, path=path)
    assert c["status"] == "warn" and "UTC" in c["summary"]
    assert D.check_timezone(None, path=path)["status"] == "skip"


def test_org_ideas_file_present_missing_unreadable(tmp_path):
    p = tmp_path / "ideas.org"
    assert D.check_org_ideas_file({"org_ideas_file": str(p)})["status"] == "warn"
    p.write_text("* IDEA x\n")
    assert D.check_org_ideas_file({"org_ideas_file": str(p)})["status"] == "ok"
    assert D.check_org_ideas_file(None)["status"] == "skip"
    if os.geteuid() == 0:
        return                                                    # root reads anything
    p.chmod(0)
    try:
        assert D.check_org_ideas_file({"org_ideas_file": str(p)})["status"] == "fail"
    finally:
        p.chmod(0o644)


def test_data_dir_writable_absent_readonly(tmp_path):
    d = tmp_path / "data"
    assert D.check_data_dir(d)["status"] == "warn"
    d.mkdir()
    assert D.check_data_dir(d)["status"] == "ok"
    if os.geteuid() == 0:
        return
    d.chmod(0o500)
    try:
        assert D.check_data_dir(d)["status"] == "fail"
        assert D.check_data_dir(d / "sub")["status"] == "fail"    # nearest parent read-only
    finally:
        d.chmod(0o700)


# ---- skills / completion -------------------------------------------------------------------

def test_skills_linked_missing_stale(home, tmp_path):
    cfg = {"nw_checkout": str(tmp_path / "checkout")}
    dest = tmp_path / "skills-dest"
    c = D.check_skills(cfg, dest=dest)
    assert c["status"] == "warn" and "nw-demo: not installed" in c["detail"]
    assert c["fix"] == "nw skills install"
    SK.install(dest=dest, source=tmp_path / "checkout" / "skills")
    assert D.check_skills(cfg, dest=dest)["status"] == "ok"
    copy_dest = tmp_path / "copy-dest"
    SK.install(dest=copy_dest, mode="copy", source=tmp_path / "checkout" / "skills")
    assert D.check_skills(cfg, dest=copy_dest)["status"] == "ok"
    (tmp_path / "checkout" / "skills" / "nw-demo" / "SKILL.md").write_text("changed\n")
    c = D.check_skills(cfg, dest=copy_dest)
    assert c["status"] == "warn" and "copied (stale)" in c["detail"]


def test_skills_skip_without_checkout(monkeypatch):
    from nightwright import rules
    monkeypatch.setattr(rules, "discover_nw_checkout", lambda: None)
    assert D.check_skills({})["status"] == "skip"


def test_completion_matching_missing_stale_foreign_unknown(home):
    assert D.check_completion("/bin/tcsh")["status"] == "skip"
    assert D.check_completion("")["status"] == "skip"
    c = D.check_completion("/bin/bash")
    assert c["status"] == "warn" and c["fix"] == "nw completion install --shell bash"
    path = C.install("bash")
    assert D.check_completion("/usr/bin/bash")["status"] == "ok"
    path.write_text(C._MARKER + "old body\n")
    c = D.check_completion("/bin/bash")
    assert c["status"] == "warn" and "stale" in c["summary"]
    path.write_text("# someone else's\n")
    c = D.check_completion("/bin/bash")
    assert c["status"] == "warn" and "not nightwright" in c["summary"]


# ---- agentic -------------------------------------------------------------------------------

def _acfg(tmp_path, **agentic):
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
            "agentic": {"lease_ttl_s": 120, "profiles": {}, **agentic}}


def test_missing_prices_conductor_and_steward_override(tmp_path):
    cfg = _acfg(tmp_path, conductor={"prices": {"claude-sonnet-5-5": PRICE}})
    assert L.missing_prices(cfg) == []
    assert D.check_prices(cfg)["status"] == "ok"
    cfg["agentic"]["conductor"]["launch"] = {"steward": {"model": "claude-haiku-5-5"}}
    assert L.missing_prices(cfg) == [("steward", "claude-haiku-5-5")]
    c = D.check_prices(cfg)
    assert c["status"] == "fail" and "agentic.conductor.prices.claude-haiku-5-5" in c["fix"]
    assert L.missing_prices(_acfg(tmp_path)) == [("conductor", "claude-sonnet-5-5"),
                                                 ("steward", "claude-sonnet-5-5")]
    assert D.check_prices(None)["status"] == "skip"


def test_agentic_dirs(tmp_path):
    cfg = _acfg(tmp_path)
    assert D.check_agentic_dirs(cfg)["status"] == "ok"            # nearest parent is tmp_path
    if os.geteuid() == 0:
        return
    (tmp_path / "data").mkdir()
    (tmp_path / "data").chmod(0o500)
    try:
        assert D.check_agentic_dirs(cfg)["status"] == "fail"
    finally:
        (tmp_path / "data").chmod(0o700)


def _campaign(cfg, cid="SPEC-0001-x"):
    store.create_campaign(cfg, {"id": cid, "spec_id": "SPEC-0001", "state": "IMPLEMENTING"})


def test_runner_skip_ok_stale_and_unattended(tmp_path):
    cfg = _acfg(tmp_path)
    assert D.check_runner(cfg)["status"] == "skip"
    t0 = dt.datetime(2026, 10, 25, 12, 0, tzinfo=dt.timezone.utc)
    lease = LS.acquire(cfg, now=t0)
    try:
        assert D.check_runner(cfg, now=t0 + dt.timedelta(seconds=10))["status"] == "ok"
        c = D.check_runner(cfg, now=t0 + dt.timedelta(seconds=500))
        assert c["status"] == "warn" and "stale" in c["summary"]
    finally:
        lease.release()
    _campaign(cfg)
    c = D.check_runner(cfg)
    assert c["status"] == "warn" and c["fix"] == "nw queue run --detach"


def test_conductor_session_present_absent(tmp_path):
    cfg = _acfg(tmp_path)
    assert D.check_conductor(cfg)["status"] == "skip"
    _campaign(cfg)
    assert D.check_conductor(cfg)["status"] == "warn"
    CC.record_session(cfg, "conductor", env={"CLAUDE_CODE_SESSION_ID": "abc"})
    c = D.check_conductor(cfg)
    assert c["status"] == "ok" and "abc" in c["detail"]


def test_workers_absent_valid_unparseable(tmp_path):
    cfg = _acfg(tmp_path)
    assert D.check_workers(cfg)["status"] == "skip"
    p = tmp_path / "data" / "agentic" / "workers.json"
    p.parent.mkdir(parents=True)
    p.write_text("")
    assert D.check_workers(cfg)["status"] == "skip"
    p.write_text(json.dumps({"schema": "nw.workers.v1", "workers": [
        {"name": "box", "ssh": "box"}, {"name": "off", "ssh": "off", "enabled": False}]}))
    c = D.check_workers(cfg)
    assert c["status"] == "ok" and c["summary"] == "1/2 workers enabled"
    assert "nw workers check" in c["detail"]
    p.write_text("{not json")
    assert D.check_workers(cfg)["status"] == "fail"


def test_workers_without_ssh_dir_warn(tmp_path, monkeypatch):
    from nightwright.agentic import workers as W
    cfg = _acfg(tmp_path)
    p = tmp_path / "data" / "agentic" / "workers.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"schema": "nw.workers.v1", "workers": [{"name": "b", "ssh": "b"}]}))
    monkeypatch.setattr(W, "ssh_dir", lambda c: None)
    assert D.check_workers(cfg)["status"] == "warn"


# ---- projects ------------------------------------------------------------------------------

def test_project_config_valid_invalid_no_gates_absent_missing(home, tmp_path):
    repo = tmp_path / "foo"
    cfg = write_config(home, f"outbox_targets:\n  Foo: {{repo_path: {repo}}}\n")
    assert D.check_project_config(cfg, "Foo", repo)["status"] == "fail"          # root missing
    repo.mkdir()
    assert D.check_project_config(cfg, "Foo", repo)["status"] == "skip"
    assert D.check_project_profiles(cfg, "Foo", repo)["status"] == "skip"
    (repo / ".nw").mkdir()
    y = repo / ".nw" / "project.yaml"
    y.write_text(project_yaml("Foo"))
    c = D.check_project_config(cfg, "Foo", repo)
    assert c["status"] == "ok" and c["summary"] == "1 loop / 1 close gates"
    assert D.check_project_profiles(cfg, "Foo", repo)["status"] == "ok"
    y.write_text("schema: nw.project.v1\nproject: Foo\n")
    c = D.check_project_config(cfg, "Foo", repo)
    assert c["status"] == "warn" and "loop / close" in c["summary"]
    y.write_text("schema: nw.project.v1\nproject: Foo\n"
                 "gates:\n  - {name: lint, cmd: 'true', when: loop}\n")
    c = D.check_project_config(cfg, "Foo", repo)                        # loop only: still warn
    assert c["status"] == "warn" and c["summary"] == "no gates for close"
    y.write_text("schema: nw.project.v1\nbogus: 1\n")
    c = D.check_project_config(cfg, "Foo", repo)
    assert c["status"] == "fail" and "bogus" in c["detail"]


def test_project_broken_profile_fails(home, tmp_path):
    repo = tmp_path / "foo"
    (repo / ".nw" / "profiles").mkdir(parents=True)
    (repo / ".nw" / "project.yaml").write_text(project_yaml("Foo"))
    (repo / ".nw" / "profiles" / "broken.yaml").write_text("schema: nw.profile.v1\nbogus: 1\n")
    cfg = write_config(home, f"outbox_targets:\n  Foo: {{repo_path: {repo}}}\n")
    c = D.check_project_profiles(cfg, "Foo", repo)
    assert c["status"] == "fail" and "broken" in c["detail"]
    assert c["fix"] == "nw profiles check --project Foo"


def test_profiles_check_all(tmp_path):
    cfg = {"config_dir": str(tmp_path / "cfg"), "agentic": {"profiles": {},
                                                           "default_profile": "ghost"}}
    res = PR.check_all(cfg)
    names = [r["name"] for r in res]
    assert {"balanced", "frugal", "thorough"} <= set(names) and names[-1] == "ghost"
    assert all(r["ok"] for r in res if r["name"] != "ghost")
    ghost = res[-1]
    assert ghost["ok"] is False and ghost["error"]


# ---- legacy / retention --------------------------------------------------------------------

def test_legacy_wt_dirs(home):
    assert D.check_legacy_wt()["status"] == "ok"
    (home / ".config" / "wt").mkdir()
    assert D.check_legacy_wt()["status"] == "ok"                       # empty is fine
    (home / ".config" / "wt" / "config.yaml").write_text("x: 1\n")
    c = D.check_legacy_wt()
    assert c["status"] == "warn" and c["fix"] == "nw migrate-from-wt"


def test_retention(tmp_path):
    settings = tmp_path / "settings.json"
    hist = tmp_path / "history.jsonl"
    today = dt.date(2026, 11, 1)
    hist.write_text(json.dumps({"day": "2026-09-01"}) + "\n")
    c = D.check_retention(hist, settings_path=settings, today=today)
    assert c["status"] == "warn" and "2026-09-01" in c["summary"]       # absent -> 30 days
    settings.write_text(json.dumps({"cleanupPeriodDays": 365}))
    assert D.check_retention(hist, settings_path=settings, today=today)["status"] == "ok"
    settings.write_text(json.dumps({"cleanupPeriodDays": 30}))
    hist.write_text(json.dumps({"day": "2026-10-30"}) + "\n")
    assert D.check_retention(hist, settings_path=settings, today=today)["status"] == "ok"
    hist.unlink()
    assert D.check_retention(hist, settings_path=settings, today=today)["status"] == "warn"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads chmod 000 files")
def test_retention_unreadable_settings_is_plain_warn(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"cleanupPeriodDays": 365}))
    settings.chmod(0)
    try:
        c = D.check_retention(tmp_path / "none.jsonl", settings_path=settings)
    finally:
        settings.chmod(0o600)
    assert c["status"] == "warn" and "does not read" in c["summary"]
    assert "nightwright bug" not in (c["fix"] or "")


# ---- run / CLI -----------------------------------------------------------------------------

def _clean(home, tmp_path):
    """A correctly set-up tmp HOME: timezone + prices, ideas file, skills, completion."""
    cfg = write_config(home)
    (home / "ideas.org").write_text("* IDEA x\n")
    SK.install(source=tmp_path / "checkout" / "skills")                 # into tmp HOME/.claude
    C.install("bash")
    (home / ".claude" / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 365}))
    return cfg


def test_clean_environment_has_no_findings(home, tmp_path):
    cfg = _clean(home, tmp_path)
    t = Tools()
    checks = D.run(cfg, which=t.which, run_cmd=t.run)
    allowed = {"install.nw_on_path", "data.dir"}       # fake nw path; data dir not created yet
    bad = {c["id"]: c["status"] for c in checks
           if c["status"] in ("warn", "fail") and c["id"] not in allowed}
    assert bad == {}
    assert D.payload(checks)["ok"] is True


def test_check_that_raises_becomes_fail(home, tmp_path, monkeypatch):
    cfg = _clean(home, tmp_path)
    monkeypatch.setattr(D, "check_legacy_wt", lambda: 1 / 0)
    t = Tools()
    checks = by_id(D.run(cfg, which=t.which, run_cmd=t.run))
    assert checks["legacy.wt_dirs"]["status"] == "fail"
    assert "ZeroDivisionError" in checks["legacy.wt_dirs"]["summary"]
    assert checks["retention.cleanup_period"]["status"] == "ok"        # later checks still ran


def _snapshot(root):
    return {str(p): p.read_bytes() for p in Path(root).rglob("*") if p.is_file()} | {
        str(p): None for p in Path(root).rglob("*") if not p.is_file()}


def test_read_only_and_offline(home, tmp_path, monkeypatch):
    repo = tmp_path / "foo"
    (repo / ".nw").mkdir(parents=True)
    (repo / ".nw" / "project.yaml").write_text(project_yaml("Foo")
                                              + "merge: {policy: pr}\n")
    _clean(home, tmp_path)
    cfg = write_config(home, f"outbox_targets:\n  Foo: {{repo_path: {repo}}}\n")
    _campaign(cfg)
    w = Path(cfg["data_dir"]) / "agentic" / "workers.json"
    w.write_text(json.dumps({"schema": "nw.workers.v1", "workers": [{"name": "b", "ssh": "b"}]}))
    before = _snapshot(tmp_path)

    def no_socket(*a, **k):
        raise AssertionError("doctor opened a socket")

    real_run = subprocess.run

    def guarded_run(cmd, *a, **k):
        argv = [str(x) for x in cmd]
        if Path(argv[0]).name == "ssh" or argv[1:3] == ["auth", "status"]:
            raise AssertionError(f"doctor ran {argv}")
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(socket, "socket", no_socket)
    monkeypatch.setattr(subprocess, "run", guarded_run)
    t = Tools()
    checks = D.run(cfg, which=t.which, run_cmd=t.run)
    assert len(checks) > 20 and not any("crashed" in c["summary"] for c in checks)
    assert by_id(checks)["tools.gh_auth"]["status"] == "ok"
    assert all(c[1:] != ["auth", "status"] for c in t.calls)
    assert _snapshot(tmp_path) == before


def invoke(*args):
    return CliRunner().invoke(cli, ["doctor", *args])


def test_json_validates_against_schema(home, tmp_path):
    _clean(home, tmp_path)
    r = invoke("--json")
    doc = json.loads(r.output)
    jsonschema.validate(doc, D.DOCTOR_SCHEMA)
    assert doc["schema"] == "nw.doctor.v1"
    assert doc["ok"] == (doc["counts"]["fail"] == 0)
    for s in D.STATUSES:
        assert doc["counts"][s] == sum(1 for c in doc["checks"] if c["status"] == s)
    assert r.exit_code == (0 if doc["ok"] else 1)
    for c in doc["checks"]:
        if c["status"] in ("ok", "skip"):
            assert c["fix"] is None


def test_exit_codes_warn_only_then_missing_price(home, tmp_path, monkeypatch):
    t = Tools()
    monkeypatch.setattr(D.shutil, "which", t.which)
    monkeypatch.setattr(D, "_entry_points", lambda argv0=None: {Path("/fake/bin/nw")})
    real_run = subprocess.run
    monkeypatch.setattr(D.subprocess, "run", lambda cmd, *a, **k: (
        t.run(cmd, **k) if str(cmd[0]).startswith("/fake/") else real_run(cmd, *a, **k)))
    write_config(home, timezone=False)                                  # warns only
    r = invoke("--json")
    doc = json.loads(r.output)
    assert doc["counts"]["warn"] > 0 and doc["counts"]["fail"] == 0, doc
    assert r.exit_code == 0
    write_config(home, timezone=False, prices=False)                    # SPEC-0854: none priced
    r = invoke("--json")
    assert r.exit_code == 0, r.output
    prices = by_id(json.loads(r.output)["checks"])["agentic.prices"]
    assert prices["status"] == "warn" and "only to launch" in prices["summary"] and prices["fix"]
    write_config(home, "agentic:\n  conductor:\n    prices: {}\n", timezone=False, prices=False)
    r = invoke("--json")
    assert r.exit_code == 0, r.output
    assert by_id(json.loads(r.output)["checks"])["agentic.prices"]["status"] == "warn"
    write_config(home, "agentic:\n  conductor:\n    prices:\n      other-: {input: 1, output: 2}\n",
                 timezone=False, prices=False)                          # configured, and missed
    r = invoke("--json")
    assert r.exit_code == 1
    assert by_id(json.loads(r.output)["checks"])["agentic.prices"]["status"] == "fail"


# ---- SPEC-0854: the git remote of a pull-request project ---------------------------------------

@pytest.mark.parametrize("policy,remote", [("pr", None), ("draft-pr", "upstream")])
def test_project_remote_fails_without_it_and_is_ok_with_it(home, tmp_path, policy, remote):
    repo = tmp_path / "foo"
    (repo / ".nw").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    extra = f", remote: {remote}" if remote else ""
    (repo / ".nw" / "project.yaml").write_text(
        project_yaml("Foo") + f"merge: {{policy: {policy}{extra}}}\n")
    cfg = write_config(home, f"outbox_targets:\n  Foo: {{repo_path: {repo}}}\n")
    name = remote or "origin"
    t = Tools()
    c = by_id(D.run(cfg, which=t.which, run_cmd=t.run))["project.Foo.remote"]
    assert c["status"] == "fail" and name in c["summary"]
    assert f"git remote add {name} <url>" in c["fix"] and "merge.policy: merge" in c["fix"]
    subprocess.run(["git", "-C", str(repo), "remote", "add", name,
                    "https://example.invalid/x.git"], check=True)
    c = by_id(D.run(cfg, which=t.which, run_cmd=t.run))["project.Foo.remote"]
    assert c["status"] == "ok" and name in c["summary"] and c["fix"] is None


@pytest.mark.parametrize("merge", ["", "merge: {policy: merge}\n",
                                   "merge: {policy: bogus}\n"])   # `.config` reports it
def test_project_remote_is_not_checked_for_a_merge_project(home, tmp_path, merge):
    repo = tmp_path / "foo"
    (repo / ".nw").mkdir(parents=True)
    (repo / ".nw" / "project.yaml").write_text(project_yaml("Foo") + merge)
    cfg = write_config(home, f"outbox_targets:\n  Foo: {{repo_path: {repo}}}\n")
    t = Tools()
    ids = set(by_id(D.run(cfg, which=t.which, run_cmd=t.run)))
    assert "project.Foo.config" in ids and "project.Foo.remote" not in ids


def test_malformed_config_reported_not_raised(home):
    (home / ".config/nightwright/config.yaml").write_text("timezone: [unclosed\n")
    r = invoke("--json")
    assert r.exit_code == 1 and (r.exception is None or isinstance(r.exception, SystemExit))
    doc = json.loads(r.output)
    checks = by_id(doc["checks"])
    assert checks["config.parse"]["status"] == "fail"
    assert "yaml" in checks["config.parse"]["detail"].lower()
    for id in ("config.timezone", "agentic.prices", "agentic.runner", "skills.installed"):
        assert checks[id]["status"] == "skip" and checks[id]["summary"] == D.NO_CONFIG
    r = invoke()
    assert r.exit_code == 1 and "Traceback" not in r.output
    assert "config.parse" in r.output
    other = CliRunner().invoke(cli, ["projects", "--json"])           # other commands still raise
    assert other.exit_code != 0 and other.exception is not None
    assert not isinstance(other.exception, SystemExit)


def test_project_option_limits_and_rejects_unknown(home, tmp_path):
    for name in ("Foo", "Bar"):
        (tmp_path / name / ".nw").mkdir(parents=True)
        (tmp_path / name / ".nw" / "project.yaml").write_text(project_yaml(name))
    write_config(home, "outbox_targets:\n"
                 f"  Foo: {{repo_path: {tmp_path / 'Foo'}}}\n"
                 f"  Bar: {{repo_path: {tmp_path / 'Bar'}}}\n")
    ids = [c["id"] for c in json.loads(invoke("--json").output)["checks"]]
    assert "project.Foo.config" in ids and "project.Bar.config" in ids
    ids = [c["id"] for c in json.loads(invoke("--json", "--project", "Foo").output)["checks"]]
    proj = [i for i in ids if i.startswith("project.")]
    assert proj == ["project.Foo.config", "project.Foo.profiles"]
    r = invoke("--project", "Nope")
    assert r.exit_code == 2 and "unknown project" in r.output


def test_invalid_checkout_with_project_reports_not_raises(home, tmp_path):
    repo = tmp_path / "Foo"
    (repo / ".nw").mkdir(parents=True)
    (repo / ".nw" / "project.yaml").write_text(project_yaml("Foo"))
    write_config(home, f"outbox_targets:\n  Foo: {{repo_path: {repo}}}\n")
    path = home / ".config/nightwright/config.yaml"
    not_a_checkout = tmp_path / "typo"
    not_a_checkout.mkdir()
    path.write_text(path.read_text().replace(str(tmp_path / "checkout"), str(not_a_checkout)))
    r = invoke("--project", "Foo", "--json")
    assert r.exit_code == 1 and (r.exception is None or isinstance(r.exception, SystemExit))
    assert "Traceback" not in r.output
    doc = json.loads(r.output)
    jsonschema.validate(doc, D.DOCTOR_SCHEMA)
    checks = by_id(doc["checks"])
    assert checks["install.checkout"]["status"] == "fail"
    assert checks["tools.gh_auth"]["status"] != "fail"
    assert checks["project.Foo.config"]["status"] == "ok"            # outbox project still checked
    assert not [i for i in checks if i.startswith("project.Meta-Tools")]
    ids = [c["id"] for c in json.loads(invoke("--json").output)["checks"]]
    assert "project.Foo.config" in ids
    meta = by_id(json.loads(invoke("--json").output)["checks"])["project.Meta-Tools.config"]
    assert meta["status"] == "fail" and meta["summary"] == "research root did not resolve"


def test_bad_config_values_do_not_escape_run(home, tmp_path):
    cfg = _clean(home, tmp_path)
    cfg["history_file"] = 2026                                          # not a string
    t = Tools()
    checks = by_id(D.run(cfg, which=t.which, run_cmd=t.run))
    assert checks["retention.cleanup_period"]["status"] == "fail"
    assert checks["legacy.wt_dirs"]["status"] == "ok"                   # the rest still ran
    cfg["history_file"], cfg["data_dir"] = "history.jsonl", 7
    checks = by_id(D.run(cfg, which=t.which, run_cmd=t.run))
    assert checks["data.dir"]["status"] == "fail"
    assert checks["retention.cleanup_period"]["status"] == "fail"


def test_gh_auth_pr_scan_crash_stays_in_its_check(home, tmp_path, monkeypatch):
    cfg = _clean(home, tmp_path)
    monkeypatch.setattr(D, "pr_projects", lambda cfg, roots: 1 / 0)
    t = Tools()
    checks = by_id(D.run(cfg, which=t.which, run_cmd=t.run))
    assert checks["tools.gh_auth"]["status"] == "fail"
    assert "ZeroDivisionError" in checks["tools.gh_auth"]["summary"]
    assert checks["install.checkout"]["status"] == "ok"


def test_project_without_research_root_is_reported_as_skip(home):
    write_config(home, "outbox_targets:\n  Jerome: {repo_path: ''}\n")
    r = invoke("--json", "--project", "Jerome")
    assert r.exit_code in (0, 1) and (r.exception is None or isinstance(r.exception, SystemExit))
    checks = by_id(json.loads(r.output)["checks"])
    proj = sorted(i for i in checks if i.startswith("project."))
    assert proj == ["project.Jerome.config", "project.Jerome.profiles"]
    assert checks["project.Jerome.config"]["status"] == "skip"
    assert "no research root" in checks["project.Jerome.config"]["summary"]
    ids = [c["id"] for c in json.loads(invoke("--json").output)["checks"]]
    assert "project.Jerome.config" not in ids                   # only reported when asked for


def test_unlistable_projects_reported_under_own_id(home, tmp_path, monkeypatch):
    from nightwright import rules
    cfg = write_config(home)
    def boom(cfg):
        raise ValueError("mappings.yaml: bad")
    monkeypatch.setattr(rules, "registered_projects", boom)
    t = Tools()
    checks = by_id(D.run(cfg, which=t.which, run_cmd=t.run))
    assert checks["install.projects"]["status"] == "fail"
    assert "mappings.yaml: bad" in checks["install.projects"]["detail"]
    assert checks["tools.gh_auth"]["status"] == "skip"
    r = invoke("--project", "Foo", "--json")                        # no usage error, no traceback
    assert r.exit_code == 1 and by_id(json.loads(r.output)["checks"])["install.projects"]


def test_schema_accepts_project_names_with_spaces():
    doc = D.payload([D.check("project.My Proj.config", "ok", "fine")])
    jsonschema.validate(doc, D.DOCTOR_SCHEMA)


def test_human_output_groups_fix_hints_and_counts(home, tmp_path, monkeypatch):
    monkeypatch.setattr("nightwright.config.system_timezone", lambda: None)     # SPEC-0875
    write_config(home, timezone=False)
    r = CliRunner().invoke(cli, ["doctor"], env={"COLUMNS": "200"})
    out = r.output
    checks = D.run(load_config(), which=Tools().which, run_cmd=Tools().run)
    groups = list(dict.fromkeys(c["group"] for c in checks))      # first-appearance order
    lines = out.splitlines()
    heads = []
    for g in groups:
        at = [i for i, ln in enumerate(lines) if ln.strip() == g]
        assert len(at) == 1, f"group heading {g!r} is not exactly one line of its own"
        heads.append(at[0])
    assert heads == sorted(heads)                                  # headings in run order
    bounds = heads + [len(lines)]
    for g, lo, hi in zip(groups, bounds, bounds[1:]):
        body = "\n".join(lines[lo + 1:hi])
        for c in checks:
            if c["group"] == g:
                assert c["id"] in body, f"{c['id']} not under its {g!r} heading"
    assert "config.timezone" in out and "fix:" not in out
    last = out.strip().splitlines()[-1]
    assert last.endswith("skip") and " ok · " in last and " warn · " in last
    r = CliRunner().invoke(cli, ["doctor", "--fix-hints"], env={"COLUMNS": "200"})
    assert "fix: set `timezone:" in r.output


def test_human_output_detail_only_under_warn_and_fail(home, tmp_path, monkeypatch):
    write_config(home)
    fake = [D.check("tools.okay", "ok", "fine", detail="OK-DETAIL"),
            D.check("tools.warny", "warn", "hmm", detail="WARN-DETAIL", fix="FIX-W"),
            D.check("tools.faily", "fail", "bad", detail="FAIL-DETAIL", fix="FIX-F"),
            D.check("tools.skippy", "skip", "n/a", detail="SKIP-DETAIL")]
    monkeypatch.setattr(D, "run", lambda *a, **k: list(fake))
    out = CliRunner().invoke(cli, ["doctor"], env={"COLUMNS": "200"}).output
    assert "WARN-DETAIL" in out and "FAIL-DETAIL" in out
    assert "OK-DETAIL" not in out and "SKIP-DETAIL" not in out
    lines = out.splitlines()
    assert "WARN-DETAIL" in lines[next(i for i, l in enumerate(lines) if "tools.warny" in l) + 1]
    assert "FIX-W" not in out
    assert out.strip().splitlines()[-1] == "1 ok · 1 warn · 1 fail · 1 skip"


def test_help_lists_options():
    r = CliRunner().invoke(cli, ["doctor", "--help"])
    assert r.exit_code == 0
    for opt in ("--json", "--project", "--fix-hints"):
        assert opt in r.output


def test_launch_fresh_warn_then_ok(tmp_path, monkeypatch):
    """SPEC-0424: a launch record without (or with an old) launch hash warns with its fix."""
    from nightwright import rules
    (tmp_path / "foo").mkdir()
    monkeypatch.setattr(rules, "projects_payload", lambda cfg: {"projects": [
        {"name": "Foo", "research": {"root": str(tmp_path / "foo")}},
        {"name": rules.INTERNAL_PROJECT, "research": {"root": str(tmp_path / "foo")}}]})
    cfg = _acfg(tmp_path, conductor={"prices": {"claude-sonnet-5-5": PRICE}})
    assert D.check_launch_fresh(None)["status"] == "skip"
    assert D.check_launch_fresh(cfg)["status"] == "skip"
    CC.record_session(cfg, "steward:Foo", {}, source="launch", session_id="s1",
                      extra={"launch_hash": "sha256:0000000000000000"})
    c = D.check_launch_fresh(cfg)
    assert c["status"] == "warn" and "steward:Foo" in c["summary"]
    assert c["fix"] == "nw queue steward-launch Foo --resume"
    plan = L.build_plan(cfg, "steward", "Foo", session_id="s1")
    plan["resumed"] = True
    L.register(cfg, plan)
    c = D.check_launch_fresh(cfg)
    assert c["status"] == "ok" and c["fix"] is None
    assert any(x["id"] == "agentic.launch_fresh" for x in D.run(cfg, which=lambda n: None,
                                                                  run_cmd=lambda *a, **k: None))


# ---- SPEC-0579: review follow-ups ----------------------------------------------------------

def test_gh_version_failure_is_warn():
    which = lambda n: "/x/gh"
    c = D.check_gh(which=which, run_cmd=lambda cmd, **k: _proc(cmd, 2))
    assert c["status"] == "warn" and "exited 2" in c["summary"]
    assert c["fix"] == "reinstall the GitHub CLI" and c["detail"] == "/x/gh"

    def hang(cmd, **k):
        raise subprocess.TimeoutExpired(cmd, 5)

    def boom(cmd, **k):
        raise OSError("exec format error")
    c = D.check_gh(which=which, run_cmd=hang)
    assert c["status"] == "warn" and "over 5 s" in c["summary"]
    assert c["fix"] == "reinstall the GitHub CLI"
    c = D.check_gh(which=which, run_cmd=boom)
    assert c["status"] == "warn" and "could not run" in c["summary"]
    assert c["fix"] == "reinstall the GitHub CLI"


@pytest.mark.parametrize("cfg", [{}, {"org_ideas_file": ""}, {"org_ideas_file": None}])
def test_org_ideas_file_unset_is_warn(cfg):
    c = D.check_org_ideas_file(cfg)
    assert c["status"] == "warn" and c["summary"] == "org_ideas_file is unset"
    assert "org_ideas_file:" in c["fix"]


def test_org_ideas_file_unset_shows_in_run(home):
    cfg = write_config(home)
    cfg.pop("org_ideas_file", None)
    t = Tools()
    c = by_id(D.run(cfg, which=t.which, run_cmd=t.run))["config.org_ideas_file"]
    assert c["status"] == "warn" and c["summary"] == "org_ideas_file is unset"


@pytest.fixture
def venv(tmp_path, monkeypatch):
    b = tmp_path / "venv" / "bin"
    b.mkdir(parents=True)
    (b / "python").write_text("")
    (b / "nw").write_text("")
    monkeypatch.setattr(D.sys, "executable", str(b / "python"))
    return b


def test_entry_points_default_detection(venv, tmp_path):
    script = tmp_path / "elsewhere" / "nw"
    script.parent.mkdir()
    script.write_text("")
    assert D._entry_points(argv0=str(script)) == {script.resolve(), (venv / "nw").resolve()}
    for argv0 in ("pytest", "python -m nightwright", ""):
        assert D._entry_points(argv0=argv0) == {(venv / "nw").resolve()}


def test_nw_on_path_default_entry_points(venv, tmp_path, monkeypatch):
    monkeypatch.setattr(D.sys, "argv", ["pytest"])
    assert D.check_nw_on_path(which=lambda n: str(venv / "nw"))["status"] == "ok"
    link = tmp_path / "link-nw"
    link.symlink_to(venv / "nw")
    assert D.check_nw_on_path(which=lambda n: str(link))["status"] == "ok"
    other = tmp_path / "other-nw"
    other.write_text("")
    c = D.check_nw_on_path(which=lambda n: str(other))
    assert c["status"] == "warn" and str(other) in c["detail"] and str(venv / "nw") in c["detail"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads chmod 000 dirs")
@pytest.mark.parametrize("where", ["project", "user"])
def test_project_unreadable_profiles_dir_fails_not_crashes(home, tmp_path, where):
    repo = tmp_path / "foo"
    (repo / ".nw" / "profiles").mkdir(parents=True)
    (repo / ".nw" / "project.yaml").write_text(project_yaml("Foo"))
    cfg = write_config(home, f"outbox_targets:\n  Foo: {{repo_path: {repo}}}\n")
    if where == "project":
        bad = repo / ".nw" / "profiles"
    else:
        bad = Path(cfg["config_dir"]) / "profiles"
        bad.mkdir()
    bad.chmod(0)
    try:
        rows = PR.check_all(cfg, project_root=repo)
        assert len(rows) == 1 and rows[0]["name"] == "<profiles>" and rows[0]["layers"] is True
        assert rows[0]["ok"] is False and str(bad) in rows[0]["error"]
        c = D.check_project_profiles(cfg, "Foo", repo)
        assert c["status"] == "fail" and c["summary"] == "profiles dir unreadable"
        assert c["detail"] == rows[0]["error"] and "crashed" not in c["summary"]
        assert "nw profiles check --project Foo" in c["fix"]
        t = Tools()
        checks = by_id(D.run(cfg, which=t.which, run_cmd=t.run, project="Foo"))
        assert checks["project.Foo.profiles"]["summary"] == "profiles dir unreadable"
        assert "project.Foo.config" in checks and "tools.uv" in checks
        r = CliRunner().invoke(cli, ["profiles", "check", "--project", "Foo"],
                               env={"COLUMNS": "200"})
        assert isinstance(r.exception, SystemExit) and r.exit_code == 1
        assert str(bad) in r.output.replace("\n", "") and "✗" in r.output
    finally:
        bad.chmod(0o755)


def test_profiles_named_profiles_not_misreported(home, tmp_path):
    repo = tmp_path / "foo"
    (repo / ".nw" / "profiles").mkdir(parents=True)
    (repo / ".nw" / "project.yaml").write_text(project_yaml("Foo"))
    (repo / ".nw" / "profiles" / "profiles.yaml").write_text("schema: nw.profile.v1\nbogus: 1\n")
    cfg = write_config(home, f"outbox_targets:\n  Foo: {{repo_path: {repo}}}\n")
    c = D.check_project_profiles(cfg, "Foo", repo)
    assert c["status"] == "fail" and "1 of " in c["summary"]
    assert c["summary"].endswith("profiles do not resolve")


def _workers_cfg(tmp_path):
    cfg = _acfg(tmp_path)
    p = tmp_path / "data" / "agentic" / "workers.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"schema": "nw.workers.v1", "workers": [{"name": "b", "ssh": "b"}]}))
    return cfg


def test_workers_ssh_dir_problem(tmp_path):
    from nightwright.agentic import workers as W
    assert W.ssh_dir_problem(tmp_path / "absent") is None
    d = tmp_path / "d"
    d.mkdir()
    assert W.ssh_dir_problem(d) is None
    link = tmp_path / "link"
    link.symlink_to(d)
    assert W.ssh_dir_problem(link) == f"{link} is not a directory owned by this user"
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "nowhere")
    assert not dangling.exists() and W.ssh_dir_problem(dangling)
    f = tmp_path / "file"
    f.write_text("")
    assert W.ssh_dir_problem(f)


@pytest.mark.parametrize("kind", ["symlink", "dangling", "foreign"])
def test_workers_unsafe_ssh_dir_fails(tmp_path, monkeypatch, kind):
    from nightwright.agentic import workers as W
    cfg = _workers_cfg(tmp_path)
    d = tmp_path / "ssh"
    monkeypatch.setattr(W, "ssh_dir", lambda c, extra=0: d)
    assert D.check_workers(cfg)["status"] == "ok"                 # absent: nothing created
    assert not d.exists()
    if kind == "symlink":
        (tmp_path / "real").mkdir()
        d.symlink_to(tmp_path / "real")
    elif kind == "dangling":
        d.symlink_to(tmp_path / "nowhere")
    else:
        d.mkdir(mode=0o755)
        monkeypatch.setattr(W.os, "getuid", lambda uid=os.getuid(): uid + 1)
    before = (d.lstat().st_mode, sorted(tmp_path.iterdir()))
    c = D.check_workers(cfg)
    assert c["status"] == "fail" and c["summary"] == "ssh ControlPath dir is unsafe"
    assert str(d) in c["detail"] and str(d) in c["fix"]
    assert (d.lstat().st_mode, sorted(tmp_path.iterdir())) == before   # read-only
    # a dangling link never reaches ssh_dir_problem: mkdir(exist_ok) raises FileExistsError first
    msg = "File exists" if kind == "dangling" else "is not a directory owned by this user"
    with pytest.raises(OSError, match=msg):
        W.ensure_ssh_dir(cfg)


def test_workers_normal_ssh_dir_stays_ok(tmp_path, monkeypatch):
    from nightwright.agentic import workers as W
    cfg = _workers_cfg(tmp_path)
    d = tmp_path / "ssh"
    d.mkdir()
    monkeypatch.setattr(W, "ssh_dir", lambda c, extra=0: d)
    assert D.check_workers(cfg)["status"] == "ok"
    assert W.ensure_ssh_dir(cfg) == d


def test_data_dir_file_and_dangling_symlink(tmp_path):
    f = tmp_path / "afile"
    f.write_text("")
    c = D.check_data_dir(f)
    assert c["status"] == "fail" and c["summary"] == f"{f} is not a directory"
    assert "chmod" not in c["fix"] and "NW_DATA_DIR" in c["fix"]
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "gone")
    c = D.check_data_dir(link)
    assert c["status"] == "fail" and c["summary"] == f"{link} is a dangling symlink"
    assert c["detail"] == str(tmp_path / "gone") and "chmod" not in c["fix"]
    ok = tmp_path / "dir"
    ok.mkdir()
    assert D.check_data_dir(ok)["status"] == "ok"
    assert D.check_data_dir(tmp_path / "new")["status"] == "warn"


def _retention(tmp_path, monkeypatch, body, *, cc="set"):
    cc_dir = tmp_path / "cc"
    cc_dir.mkdir(exist_ok=True)
    (cc_dir / "settings.json").write_text(body)
    if cc == "set":
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cc_dir))
    elif cc == "empty":
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", "")
    else:
        monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return D.check_retention(tmp_path / "none.jsonl", today=dt.date(2026, 11, 1))


@pytest.mark.parametrize("val", ['"90"', "90.5", "true", "null"])
def test_retention_non_int_is_named(home, tmp_path, monkeypatch, val):
    c = _retention(tmp_path, monkeypatch, f'{{"cleanupPeriodDays": {val}}}')
    assert c["status"] == "warn" and "is not an integer; assuming 30" in c["summary"]
    assert repr(json.loads(val)) in c["summary"]                  # same verdict as 30 days


def test_retention_absent_key_says_unset(home, tmp_path, monkeypatch):
    c = _retention(tmp_path, monkeypatch, "{}")
    assert "unset" in c["summary"] and "not an integer" not in c["summary"]


def test_retention_claude_config_dir(home, tmp_path, monkeypatch):
    (home / ".claude").mkdir(exist_ok=True)
    (home / ".claude" / "settings.json").write_text('{"cleanupPeriodDays": 365}')
    c = _retention(tmp_path, monkeypatch, '{"cleanupPeriodDays": 7}', cc="set")
    assert "cleanupPeriodDays 7" in c["summary"] and str(tmp_path / "cc") in c["fix"]
    for cc in ("empty", "unset"):
        c = _retention(tmp_path, monkeypatch, '{"cleanupPeriodDays": 7}', cc=cc)
        assert c["status"] == "ok" and "cleanupPeriodDays 365" in c["summary"]


def test_retention_unparseable_settings_keeps_note(home, tmp_path, monkeypatch):
    for body in ("{not json", "[1, 2]"):
        c = _retention(tmp_path, monkeypatch, body)
        assert c["status"] == "warn" and "does not read / parse; assuming 30" in c["summary"]
        assert "not an integer" not in c["summary"]
