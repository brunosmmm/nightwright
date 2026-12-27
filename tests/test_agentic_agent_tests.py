"""SPEC-0798: `nw gate test`, the `agent_tests` block and what campaign agents are told. The
worker dispatch is a stub (`remote_gates.run_detached`) and the detached child a thread."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

import waits
from nightwright import completion as C
from nightwright.agentic import gate_agent_tests as AT
from nightwright.agentic import gate_jobs as J
from nightwright.agentic import gate_slots as GS
from nightwright.agentic import gates as G
from nightwright.agentic import personas as PS
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import runner as R
from nightwright.agentic import store as S
from nightwright.agentic import workers as WK
from nightwright.agentic.profiles import resolve_profile
from nightwright.cli import cli

pytestmark = pytest.mark.fast

CID = "SPEC-0900-20261227-ab12"
TOLD = ("implementer", "conflict_resolver")
REAL_FIND, REAL_CONFIG = P.find_project_for_cwd, P.project_config
OTHERS = ("spec_writer", "conformance_reviewer", "test_reviewer", "gate_triager")


def _git(cwd, *args) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
        env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}).stdout


def _repo(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / ".gitignore").write_text("ignored.txt\n")
    (path / "a.txt").write_text("a\n")
    (path / "s.txt").write_text("s\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")
    return path


def _workers(cfg, *ws):
    p = WK.path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": WK.SCHEMA, "workers": [
        {"name": n, "ssh": f"u@{n}", "slots": s, "kinds": ["gate"], "nw": "nw", "enabled": True}
        for n, s in ws]}))


def _pcfg(**over):
    return {"project": "demo", "base": "main", "remote_gates": True, "gates": [],
            "merge": {"base": "main"}, "worktrees": {"setup": ["echo wt-setup"]},
            "agent_tests": {"heavy": ["npm test", "tests/browser/**"]}, **over}


# ---- the project block ----------------------------------------------------------------------

def _load(tmp_path, block):
    p = tmp_path / "project.yaml"
    p.write_text(json.dumps({"schema": "nw.project.v1", "project": "demo",
                             **({} if block is None else {"agent_tests": block})}))
    return P.load_project_config(p)


def test_block_with_every_key_loads(tmp_path):
    block = {"heavy": ["npm test"], "setup": ["npm ci"],
             "resources": {"cpus": 8, "mem": "12G"}, "timeout_s": 900}
    assert _load(tmp_path, block)["agent_tests"] == block
    assert _load(tmp_path, None)["agent_tests"] is None


@pytest.mark.parametrize("block, path", [
    ({}, "agent_tests.heavy"),
    ({"heavy": []}, "agent_tests.heavy"),
    ({"heavy": "npm test"}, "agent_tests.heavy"),
    ({"heavy": [""]}, "agent_tests.heavy"),
    ({"heavy": ["x"], "extra": 1}, "agent_tests.extra"),
    ({"heavy": ["x"], "setup": "npm ci"}, "agent_tests.setup"),
    ({"heavy": ["x"], "resources": {"gpus": 1}}, "agent_tests.resources.gpus"),
    ({"heavy": ["x"], "timeout_s": 0}, "agent_tests.timeout_s"),
    (["x"], "agent_tests: must be a mapping"),
])
def test_bad_block_is_reported_by_key_path(tmp_path, block, path):
    with pytest.raises(ValueError) as e:
        _load(tmp_path, block)
    assert path in str(e.value)


CACHE = {"install": ["npm ci"], "key": ["package-lock.json", "web/package.json"],
         "toolchain": ["node --version"], "paths": ["node_modules", "web/node_modules"]}


def test_a_cache_block_loads(tmp_path):
    block = {"heavy": ["npm test"], "cache": CACHE}
    assert _load(tmp_path, block)["agent_tests"] == block


@pytest.mark.parametrize("cache, says", [
    *[({k: v for k, v in CACHE.items() if k != sub}, f"agent_tests.cache.{sub}: required")
      for sub in CACHE],
    *[({**CACHE, sub: bad}, f"agent_tests.cache.{sub}: required")
      for sub in CACHE for bad in ([], [""], "x", [1])],
    ({**CACHE, "extra": ["x"]}, "agent_tests.cache.extra: unknown key"),
    *[({**CACHE, sub: [bad]}, f"agent_tests.cache.{sub}: must be relative")
      for sub in ("key", "paths") for bad in ("/abs", ".", "./", "..", "a/../b")],
    ({**CACHE, "paths": ["a", "a/b"]}, "'a/b' is inside 'a'"),
    ({**CACHE, "paths": ["a/b/", "./a"]}, "'a/b/' is inside './a'"),
    ({**CACHE, "paths": ["a", "a"]}, "'a' is inside 'a'"),
    (["x"], "agent_tests.cache: must be a mapping"),
    (None, "agent_tests.cache: must be a mapping"),
])
def test_a_bad_cache_block_is_reported(tmp_path, cache, says):
    with pytest.raises(ValueError) as e:
        _load(tmp_path, {"heavy": ["x"], "cache": cache})
    assert says in str(e.value)


def test_paths_sharing_a_prefix_are_not_nested(tmp_path):
    cache = {**CACHE, "paths": ["a", "ab", "b/a"]}
    assert _load(tmp_path, {"heavy": ["x"], "cache": cache})["agent_tests"]["cache"] == cache


# ---- what the personas are told -------------------------------------------------------------

def _request(tmp_path, persona, pcfg, cfg=None, run="001"):
    cfg = cfg or {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg")}
    wt = tmp_path / "wt"
    (wt / "docs").mkdir(parents=True, exist_ok=True)
    (wt / "docs" / "x.md").write_text("---\nid: SPEC-0900\n---\n")
    st = {"id": CID, "kind": "implement", "spec_id": "SPEC-0900", "project": "demo",
          "profile": "balanced", "state": "IMPLEMENTING",
          "repo": {"root": str(wt), "base": "main", "branch": "nw/x", "worktree": str(wt)},
          "spec": {"rel_path": "docs/x.md", "internal": True},
          "counters": {"loops": 0, "runs": 0}, "cost": {"total_usd": 0.0, "cap_usd": 10.0}}
    proj = {"agents": {"permission_mode": "bypassPermissions",
                       "allowed_tools": ["Bash(uv run nw *)"]}, "gates": []}
    if pcfg is not None:
        proj.update(pcfg)
    return PS.build_request(cfg, resolve_profile(cfg), proj, st, persona,
                            run_dir=tmp_path / "runs" / f"{run}-{persona}")


@pytest.mark.parametrize("persona", TOLD)
def test_without_the_block_prompt_and_tools_are_unchanged(tmp_path, persona):
    plain = _request(tmp_path, persona, None)
    absent = _request(tmp_path, persona, {"agent_tests": None, "remote_gates": True})
    assert absent.prompt == plain.prompt and absent.allowed_tools == plain.allowed_tools
    assert plain.allowed_tools == ("Bash(uv run nw *)",)
    assert "nw gate test" not in plain.prompt


@pytest.mark.parametrize("persona", TOLD)
def test_with_the_block_the_persona_gets_the_tool_and_the_list(tmp_path, persona):
    base = _request(tmp_path, persona, None)
    req = _request(tmp_path, persona, {"agent_tests": {"heavy": ["npm test", "tests/b/**"]}})
    assert req.allowed_tools == (*base.allowed_tools, "Bash(nw gate test*)")
    added = req.prompt[len(base.prompt.rstrip("\n")):]
    assert "- `npm test`\n- `tests/b/**`" in added
    for text in ("nw gate test --cmd", "600000 ms", "--attach", "Exit 2, 3 or 4",
                 "small, quick test files"):
        assert text in added


@pytest.mark.parametrize("persona", OTHERS)
def test_no_other_persona_is_told(tmp_path, persona):
    req = _request(tmp_path, persona, {"agent_tests": {"heavy": ["npm test"]}})
    assert "nw gate test" not in req.prompt
    assert "Bash(nw gate test*)" not in req.allowed_tools


@pytest.mark.parametrize("persona", TOLD)
@pytest.mark.parametrize("off", ["remote_gates", "gate_jobs"])
def test_off_switches_leave_the_persona_untold(tmp_path, persona, off):
    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg")}
    pcfg = {"agent_tests": {"heavy": ["npm test"]}}
    if off == "remote_gates":
        pcfg["remote_gates"] = False
    else:
        cfg["agentic"] = {"gate_jobs": {"enabled": False}}
    req = _request(tmp_path, persona, pcfg, cfg=cfg)
    assert "nw gate test" not in req.prompt
    assert "Bash(nw gate test*)" not in req.allowed_tools


def test_persona_sections_differ_and_the_files_say_nothing(tmp_path):
    for name in TOLD:
        text = (Path(PS.__file__).parent / "personas" / f"{name}.md").read_text()
        assert "gate test" not in text
    impl, res = (" ".join(AT.prompt_section({}, _pcfg(), p).split()) for p in TOLD)
    assert ("Do not run the affected selection or the full suite, neither locally, nor through "
            "`nw gate run`, nor through `nw gate test`.") in impl
    assert "whole-suite" not in impl
    assert "`heavy` says where to run a test, not which tests you may run." in impl
    assert "Run the test files that cover the files you resolved." in res
    assert "a whole-suite run if you choose one, through `nw gate test`" in res
    assert "Do not" not in res


def test_build_request_names_the_run_and_a_remote_job_drops_it(tmp_path):
    req = _request(tmp_path, "implementer", None, run="007")
    assert req.env["NW_RUN_ID"] == "007-implementer"
    assert "NW_RUN_ID" not in R.request_to_job(req, req.cwd)["env"]


def test_a_continued_session_and_its_fresh_fallback_both_get_the_section(tmp_path, monkeypatch):
    from nightwright.agentic import sessions as SS
    monkeypatch.setattr(SS, "managed", lambda state, persona: True)
    monkeypatch.setattr(SS, "shape", lambda *a, **kw: {"prompt": "delta", "fresh_prompt": "full"})
    req = _request(tmp_path, "implementer", {"agent_tests": {"heavy": ["npm test"]}})
    for prompt, start in ((req.prompt, "delta"), (req.fresh_prompt, "full")):
        assert prompt.startswith(start) and "nw gate test --cmd" in prompt


# ---- the snapshot ---------------------------------------------------------------------------

def _state_of(repo: Path) -> dict:
    index = Path(_git(repo, "rev-parse", "--git-path", "index").strip())
    index = index if index.is_absolute() else repo / index
    files = {str(p.relative_to(repo)): p.read_bytes()
             for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts}
    return {"index": index.read_bytes(), "files": files,
            "head": _git(repo, "rev-parse", "HEAD"),
            "refs": _git(repo, "for-each-ref"), "stash": _git(repo, "stash", "list")}


def _show(repo, commit, name) -> str:
    return _git(repo, "show", f"{commit}:{name}")


def _names(repo, commit) -> set:
    return set(_git(repo, "ls-tree", "-r", "--name-only", commit).split())


def test_snapshot_holds_the_files_as_they_are_and_changes_nothing(tmp_path):
    repo = _repo(tmp_path / "r")
    (repo / "a.txt").write_text("modified\n")
    (repo / "s.txt").write_text("staged\n")
    _git(repo, "add", "s.txt")
    (repo / "new.txt").write_text("untracked\n")
    (repo / "ignored.txt").write_text("no\n")
    before = _state_of(repo)
    commit = AT.snapshot(repo)
    assert _state_of(repo) == before
    assert _show(repo, commit, "a.txt") == "modified\n"
    assert _show(repo, commit, "s.txt") == "staged\n"
    assert _show(repo, commit, "new.txt") == "untracked\n"
    assert "ignored.txt" not in _names(repo, commit)
    assert _git(repo, "rev-parse", f"{commit}^") == before["head"]


def test_snapshot_mid_rebase_holds_the_conflicted_file(tmp_path):
    repo = _repo(tmp_path / "r")
    _git(repo, "checkout", "-q", "-b", "feat")
    (repo / "a.txt").write_text("feat\n")
    _git(repo, "commit", "-q", "-am", "feat")
    _git(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text("main\n")
    _git(repo, "commit", "-q", "-am", "main")
    _git(repo, "checkout", "-q", "feat")
    with pytest.raises(subprocess.CalledProcessError):
        _git(repo, "rebase", "main")
    (repo / "new.txt").write_text("untracked\n")
    assert _git(repo, "ls-files", "-u")
    before = _state_of(repo)
    commit = AT.snapshot(repo)
    assert _state_of(repo) == before and _git(repo, "ls-files", "-u")
    assert "<<<<<<<" in _show(repo, commit, "a.txt")
    assert _show(repo, commit, "new.txt") == "untracked\n"


def test_snapshot_of_a_linked_worktree_changes_nothing(tmp_path):
    main = _repo(tmp_path / "main")
    wt = tmp_path / "linked"
    _git(main, "worktree", "add", "-q", "-b", "feat", str(wt))
    (wt / "a.txt").write_text("modified\n")
    (wt / "new.txt").write_text("untracked\n")
    before = _state_of(wt)
    commit = AT.snapshot(wt)
    assert _state_of(wt) == before
    assert _show(wt, commit, "a.txt") == "modified\n"
    assert _show(wt, commit, "new.txt") == "untracked\n"


# ---- the steps: setup before the commands ---------------------------------------------------

def _run_steps(tmp_path, gates) -> list:
    tmp = tmp_path / "jobtmp"
    tmp.mkdir()
    return [subprocess.run(["/bin/sh", "-c", g["cmd"]], cwd=tmp_path, capture_output=True,
                           text=True, env={**os.environ, "TMPDIR": str(tmp)}) for g in gates]


def test_steps_run_setup_first_and_commands_after_it(tmp_path):
    gates, labels = AT.steps(["echo one > order", "echo two >> order"], ["cat order"],
                             timeout_s=7, resources={"cpus": 2})
    assert [g["name"] for g in gates] == ["setup-1", "setup-2", "test-1"]
    assert labels["test-1"] == "cat order"
    assert all(g["timeout_s"] == 7 and g["resources"] == {"cpus": 2} for g in gates)
    assert _run_steps(tmp_path, gates)[-1].stdout == "one\ntwo\n"


def test_a_failing_setup_step_runs_no_later_step(tmp_path):
    gates, _ = AT.steps(["exit 7", "touch second"], ["touch ran"], timeout_s=7, resources=None)
    codes = [p.returncode for p in _run_steps(tmp_path, gates)]
    assert codes == [7, 1, 1]
    assert not (tmp_path / "second").exists() and not (tmp_path / "ran").exists()


def test_without_setup_the_command_is_run_as_given():
    gates, _ = AT.steps([], ["npm test"], timeout_s=7, resources=None)
    assert [g["cmd"] for g in gates] == ["npm test"] and "resources" not in gates[0]


# ---- the command ----------------------------------------------------------------------------

@pytest.fixture
def gw(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
           "agentic": {"gates": {"slots": 2}}}
    _workers(cfg, ("box", 4))
    project = _pcfg()
    monkeypatch.setattr(P, "find_project_for_cwd", lambda c, cwd=None: "demo")
    monkeypatch.setattr(P, "project_config", lambda c, n: project)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    for var in ("NW_CAMPAIGN", "NW_RUN_ID", "NW_BASE", "NW_MAILBOX_ADDR"):
        monkeypatch.delenv(var, raising=False)
    b = {"fail": set(), "raise": None, "block": None, "interrupted": False}
    calls, threads = [], []

    def detached(worker, pcfg, state, c, seq, gates_dir, stop=None, *, keep_changed=False):
        calls.append({"gates": pcfg["gates"], "state": state})
        if b["block"] is not None:
            b["block"].wait(30)
        if b["interrupted"]:
            return G.GateRun(seq, False, (), "", 0.0, interrupted=True)
        if b["raise"]:
            raise RG.RemoteFailure("ssh", b["raise"])
        gates_dir.mkdir(parents=True, exist_ok=True)
        res = []
        for g in pcfg["gates"]:
            ok = g["name"] not in b["fail"]
            text = "".join(f"{g['name']} line {i}\n" for i in range(1, 301))
            (gates_dir / f"001-{g['name']}.log").write_text(text)
            res.append(G.GateResult(name=g["name"], required=True, ok=ok,
                                    exit_code=0 if ok else 1, timed_out=False, duration_s=1.5,
                                    log=f"gates/001-{g['name']}.log", tail=""))
        return G.GateRun(seq, all(r.ok for r in res), tuple(res), "", 0.5, worker=worker)

    class Child:
        def __init__(self, t):
            self.t = t

        def poll(self):
            return None if self.t.is_alive() else 0

    def spawn(c, job_id, wait_s):
        b["wait_s"] = wait_s
        t = threading.Thread(target=J.execute, args=(c, job_id), daemon=True,
                             kwargs={"wait_s": wait_s, "poll_s": 0.05})
        threads.append(t)
        t.start()
        return Child(t)

    monkeypatch.setattr(RG, "run_detached", detached)
    monkeypatch.setattr(AT, "_spawn", spawn)
    monkeypatch.setattr(AT, "POLL_S", 0.02)
    yield {"cfg": cfg, "repo": repo, "project": project, "b": b, "calls": calls,
           "tmp": tmp_path}
    if b["block"] is not None:
        b["block"].set()
    for t in threads:
        waits.join(t)


def _test(gw, *args):
    return CliRunner().invoke(cli, ["gate", "test", *args], catch_exceptions=False)


def _run(gw, *args):
    return _test(gw, "--worktree", str(gw["repo"]), "--cmd", "npm test", *args)


def _last(r) -> str:
    return r.output.rstrip("\n").splitlines()[-1]


def test_a_pass_prints_id_attach_line_steps_and_setup_duration(gw):
    r = _run(gw)
    assert r.exit_code == 0, r.output
    assert r.output.splitlines()[0] == ("GATEJOB-0001: created; if this call ends first: "
                                        "nw gate test --attach GATEJOB-0001")
    assert "GATEJOB-0001: passed on box" in r.output and "setup: 1.5s" in r.output
    assert "setup-1: ok 1.5s  (echo wt-setup)" in r.output
    assert "test-1: ok 1.5s  (npm test)" in r.output and AT.RUN_HERE not in r.output
    gates = gw["calls"][0]["gates"]
    assert [g["timeout_s"] for g in gates] == [1200, 1200]
    assert gw["b"]["wait_s"] == 300.0


def test_the_block_sets_setup_resources_timeout_and_the_flags_override(gw):
    gw["project"]["agent_tests"].update(setup=["npm ci"], resources={"cpus": 8, "mem": "12G"},
                                        timeout_s=900)
    assert _run(gw).exit_code == 0
    gates = gw["calls"][0]["gates"]
    assert "npm ci" in gates[0]["cmd"] and "wt-setup" not in gates[0]["cmd"]
    assert all(g["resources"] == {"cpus": 8, "mem": "12G"} and g["timeout_s"] == 900
               for g in gates)
    (gw["repo"] / "a.txt").write_text("again\n")
    assert _run(gw, "--timeout-s", "5", "--wait-s", "9").exit_code == 0
    assert gw["calls"][1]["gates"][0]["timeout_s"] == 5 and gw["b"]["wait_s"] == 9.0


def test_without_a_cache_block_the_steps_are_the_setup_and_the_command(gw):
    assert _run(gw).exit_code == 0
    gates = gw["calls"][0]["gates"]
    assert [g["name"] for g in gates] == ["setup-1", "test-1"]
    assert gates[0]["cmd"] == '(\necho wt-setup\n) && : > "$TMPDIR/.nw-setup-1"'
    assert not any("dep_cache" in g["cmd"] for g in gates)


@pytest.mark.parametrize("setup", [None, ["npm run build:types"]])
def test_with_a_cache_block_its_step_is_first_and_setup_follows_it(gw, setup):
    gw["project"]["agent_tests"]["cache"] = CACHE
    if setup:
        gw["project"]["agent_tests"]["setup"] = setup
    r = _run(gw)
    assert r.exit_code == 0, r.output
    gates = gw["calls"][0]["gates"]
    assert [g["name"] for g in gates] == [
        "setup-dependencies", *(["setup-1"] if setup else []), "test-1"]
    assert "nightwright.agentic.dep_cache restore" in gates[0]["cmd"]
    assert "npm ci" in gates[0]["cmd"]
    assert not any("wt-setup" in g["cmd"] for g in gates)      # no fallback to worktree setup
    for g in gates[1:]:                                        # guarded by the cache step
        assert '[ -e "$TMPDIR/.nw-setup-dependencies" ]' in g["cmd"]
    assert "setup-dependencies: ok 1.5s  (dependencies)" in r.output
    assert "dependencies: " not in r.output.replace("setup-dependencies: ", "")   # no status line


def test_a_failed_cache_step_is_a_failed_setup_step(gw):
    gw["project"]["agent_tests"]["cache"] = CACHE
    gw["b"]["fail"] = {"setup-dependencies"}
    r = _run(gw)
    assert r.exit_code == 2, r.output
    assert "setup failed: setup-dependencies (dependencies)" in r.output
    assert "test-1:" not in r.output and "\ndependencies:" not in r.output


@pytest.mark.parametrize("status", ["reused (0123456789ab)",
                                    "installed and saved (0123456789ab)",
                                    "installed, not saved: cannot read key file x"])
def test_the_dependencies_line_is_read_from_the_end_of_the_steps_log(tmp_path, capsys, status):
    log = tmp_path / "deps.log"
    log.write_text(f"nw-dep-cache: reused (printed by the install)\nadded 3 packages"
                   f"\nnw-dep-cache: {status}\n")
    row = {"name": "setup-dependencies", "ok": True, "duration_s": 1.0, "log": str(log)}
    rec = {"id": "GATEJOB-0001", "status": "passed", "result": [row],
           "labels": {"setup-dependencies": "dependencies"}}
    AT.report({"data_dir": str(tmp_path)}, rec)
    assert f"\ndependencies: {status}\n" in capsys.readouterr().out


@pytest.mark.parametrize("text", ["", "added 3 packages\n",
                                  "nw-dep-cache: reused (abc)\nmore output\n", None])
def test_no_dependencies_line_without_a_status_at_the_end(tmp_path, capsys, text):
    log = tmp_path / "deps.log"                     # an older worker, or no log at all
    if text is not None:
        log.write_text(text)
    row = {"name": "setup-dependencies", "ok": True, "duration_s": 1.0, "log": str(log)}
    AT.report({"data_dir": str(tmp_path)}, {"id": "GATEJOB-0001", "status": "passed",
                                            "result": [row], "labels": {}})
    assert "\ndependencies:" not in capsys.readouterr().out


def test_base_comes_from_the_flag_then_nw_base(gw, monkeypatch):
    _git(gw["repo"], "branch", "other")
    monkeypatch.setenv("NW_BASE", "other")
    assert _run(gw).exit_code == 0
    assert gw["calls"][0]["state"]["repo"]["base"] == "other"
    assert _run(gw, "--base", "main").exit_code == 0
    assert gw["calls"][1]["state"]["repo"]["base"] == "main"


def test_a_failing_command_exits_1_with_the_last_200_lines_and_path(gw):
    gw["b"]["fail"] = {"test-1"}
    r = _run(gw)
    assert r.exit_code == 1, r.output
    assert "test-1: FAIL" in r.output
    assert "test-1 line 101\n" in r.output and "test-1 line 300" in r.output
    assert "test-1 line 100\n" not in r.output and "setup-1 line" not in r.output
    assert str(J.job_dir(gw["cfg"], "GATEJOB-0001") / "gates" / "001-test-1.log") in r.output
    assert AT.RUN_HERE not in r.output


def test_a_failing_setup_step_is_reported_as_setup_with_exit_2(gw):
    gw["b"]["fail"] = {"setup-1", "test-1"}
    r = _run(gw)
    assert r.exit_code == 2, r.output
    assert "setup failed: setup-1 (echo wt-setup)" in r.output
    assert "setup-1 line 300" in r.output
    assert "test-1:" not in r.output and "test-1 line" not in r.output
    assert _last(r) == AT.RUN_HERE


def test_transport_failure_exits_4(gw):
    gw["b"]["raise"] = "connection refused"
    r = _run(gw)
    assert r.exit_code == 4 and "connection refused" in r.output and _last(r) == AT.RUN_HERE


def test_no_placeable_worker_exits_3_and_nothing_runs(gw):
    _workers(gw["cfg"])
    r = _run(gw)
    assert r.exit_code == 3 and _last(r) == AT.RUN_HERE, r.output
    assert gw["calls"] == [] and J.list_jobs(gw["cfg"]) == []


def test_no_slot_within_wait_s_exits_3(gw):
    _workers(gw["cfg"], ("box", 1))
    with GS.acquire(gw["cfg"], "C-1", pools=[("box", 1)]):
        r = _run(gw, "--wait-s", "0.2")
    assert r.exit_code == 3 and _last(r) == AT.RUN_HERE, r.output
    assert gw["calls"] == []


@pytest.mark.parametrize("case, says", [
    ("remote_gates", "remote_gates: false"),
    ("disabled", "gate jobs are disabled"),
    ("no_git", "not inside a git repository"),
    ("no_block", "no agent_tests block"),
    ("no_cmd", "pass --cmd"),
    ("empty_cmd", "pass --cmd"),
    ("bad_base", "cannot resolve base"),
    ("unknown_id", "no test job GATEJOB-9999"),
    ("bad_id", "no test job nope"),
    ("run_job", "no test job GATEJOB-0001"),
    ("both", "exclusive"),
    ("no_project", "no registered project"),
    ("bad_config", "invalid project config"),
    ("no_commit", "git commit-tree failed"),
    ("no_snapshot", "cannot snapshot the worktree: disk full"),
    ("no_spawn", "cannot start the job: no memory"),
    ("no_gc", "cannot create the job: read-only"),
    ("no_create", "cannot create the job: read-only"),
])
def test_refusals_exit_2_with_the_run_here_line(gw, monkeypatch, case, says):
    args = ["--worktree", str(gw["repo"]), "--cmd", "npm test"]
    if case == "remote_gates":
        gw["project"]["remote_gates"] = False
    elif case == "disabled":
        gw["cfg"]["agentic"]["gate_jobs"] = {"enabled": False}
    elif case == "no_git":
        (gw["tmp"] / "plain").mkdir()
        args[1] = str(gw["tmp"] / "plain")
    elif case == "no_block":
        gw["project"]["agent_tests"] = None
    elif case == "no_cmd":
        args = args[:2]
    elif case == "empty_cmd":
        args[-1] = "  "
    elif case == "bad_base":
        args += ["--base", "nope"]
    elif case == "unknown_id":
        args = ["--attach", "GATEJOB-9999"]
    elif case == "bad_id":
        args = ["--attach", "nope"]
    elif case == "run_job":
        J.create(gw["cfg"], J.resolve(gw["cfg"], worktree=str(gw["repo"]), cmds=["true"]), "a")
        args = ["--attach", "GATEJOB-0001"]
    elif case == "both":
        args += ["--attach", "GATEJOB-0001"]
    elif case == "no_project":
        monkeypatch.setattr(P, "find_project_for_cwd", lambda c, cwd=None: None)
    elif case == "bad_config":
        def bad(c, n):
            raise ValueError("invalid project config: x")
        monkeypatch.setattr(P, "project_config", bad)
    elif case == "no_commit":
        _git(gw["tmp"], "init", "-q", "empty")
        args[1] = str(gw["tmp"] / "empty")
    elif case in ("no_snapshot", "no_spawn"):
        def fail(*a, **kw):
            raise OSError("disk full" if case == "no_snapshot" else "no memory")
        monkeypatch.setattr(AT, "snapshot" if case == "no_snapshot" else "_spawn", fail)
    elif case in ("no_gc", "no_create"):
        def readonly(*a, **kw):
            raise OSError("read-only")
        monkeypatch.setattr(J, case.removeprefix("no_"), readonly)
    r = _test(gw, *args)
    assert r.exit_code == 2, r.output
    assert says in r.output and _last(r) == AT.RUN_HERE
    assert gw["calls"] == []


def test_a_job_outlasting_block_s_exits_5_and_attach_returns_its_result(gw):
    gw["b"]["block"] = threading.Event()
    gw["b"]["fail"] = {"test-1"}
    r = _run(gw, "--block-s", "0.2")
    assert r.exit_code == 5, r.output
    assert _last(r).endswith("run: nw gate test --attach GATEJOB-0001")
    again = _test(gw, "--attach", "GATEJOB-0001", "--block-s", "0")
    assert again.exit_code == 5, again.output
    gw["b"]["block"].set()
    done = _test(gw, "--attach", "GATEJOB-0001")
    assert done.exit_code == 1 and "test-1: FAIL" in done.output, done.output


def test_a_linked_worktree_finds_its_project_in_the_registry(gw, monkeypatch):
    monkeypatch.setattr(P, "find_project_for_cwd", REAL_FIND)
    monkeypatch.setattr(P, "project_config", REAL_CONFIG)
    repo = gw["repo"]
    (repo / ".nw").mkdir()
    (repo / ".nw" / "project.yaml").write_text(json.dumps({
        "schema": "nw.project.v1", "project": "demo",
        "agent_tests": {"heavy": ["npm test"], "setup": ["echo registered"]}}))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "config")
    wt = gw["tmp"] / "worktrees" / "campaign"
    _git(repo, "worktree", "add", "-q", "-b", "nw/x", str(wt))
    gw["cfg"]["outbox_targets"] = {"demo": {"repo_path": str(repo)}}
    (wt / "new.txt").write_text("only in the worktree\n")
    monkeypatch.chdir(wt)
    r = _test(gw, "--cmd", "npm test")
    assert r.exit_code == 0, r.output
    assert "setup-1: ok 1.5s  (echo registered)" in r.output
    rec = J.read(gw["cfg"], "GATEJOB-0001")
    assert rec["project"] == "demo" and rec["worktree"] == str(wt)      # the worktree is tested
    assert _show(repo, rec["commit"], "new.txt") == "only in the worktree\n"
    gw["cfg"]["outbox_targets"] = {}
    r = _test(gw, "--cmd", "npm test")
    assert r.exit_code == 2 and "no registered project" in r.output, r.output


def test_a_git_dir_kept_elsewhere_maps_to_no_project(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(P, "find_project_for_cwd", lambda c, cwd=None: seen.append(cwd))
    repo = tmp_path / "r"
    _git(tmp_path, "init", "-q", f"--separate-git-dir={tmp_path / 'store'}", str(repo))
    assert AT.project_of({}, str(repo)) is None
    assert seen == [str(repo)]                  # no guess at a main checkout


def test_attach_completes_agent_test_jobs_only_newest_first(gw, monkeypatch):
    ctx = SimpleNamespace(obj=gw["cfg"], parent=None)
    assert C.complete_gate_job(ctx, None, "") == []                 # no jobs yet
    J.create(gw["cfg"], J.resolve(gw["cfg"], worktree=str(gw["repo"]), cmds=["true"]), "a")
    for cmd in ("echo 1", "echo 2"):
        _agent_job(gw, monkeypatch, cmd)
    assert [i.value for i in C.complete_gate_job(ctx, None, "")] == ["GATEJOB-0003",
                                                                    "GATEJOB-0002"]
    assert [i.value for i in C.complete_gate_job(ctx, None, "GATEJOB-0002")] == ["GATEJOB-0002"]


def test_a_long_log_is_read_from_its_end(tmp_path, monkeypatch):
    log = tmp_path / "x.log"
    log.write_text("".join(f"line {i:04d}\n" for i in range(1000)))
    monkeypatch.setattr(AT, "TAIL_BYTES", 95)           # nine whole 10-byte lines and a half
    assert AT._tail(log).splitlines() == [f"line {i:04d}" for i in range(991, 1000)]
    log.write_text("x" * 500)                           # one line longer than the bound
    assert AT._tail(log) == "x" * 95
    log.write_text("")
    assert AT._tail(log) == ""


def test_block_s_defaults_to_less_than_the_tool_timeout():
    option = next(p for p in cli.commands["gate"].commands["test"].params if p.name == "block_s")
    assert option.default == AT.DEFAULT_BLOCK_S == 540.0 < 600


def test_a_second_call_on_the_same_files_reuses_the_live_job(gw):
    gw["b"]["block"] = threading.Event()
    assert _run(gw, "--block-s", "0.1").exit_code == 5
    r = _run(gw, "--block-s", "0.1")
    assert "GATEJOB-0001: already running" in r.output
    assert len(J.list_jobs(gw["cfg"])) == 1


def test_lost_exits_4_and_cancelled_exits_130(gw):
    gw["b"]["interrupted"] = True
    r = _run(gw)
    assert r.exit_code == 130 and AT.RUN_HERE not in r.output, r.output
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    J.update(gw["cfg"], "GATEJOB-0001", status="running", pid=dead.pid)
    r = _test(gw, "--attach", "GATEJOB-0001")
    assert r.exit_code == 4 and _last(r) == AT.RUN_HERE, r.output


def test_an_infra_failure_is_labelled_and_a_missing_log_is_said(gw, capsys):
    rec, _ = J.create(gw["cfg"], J.resolve(gw["cfg"], worktree=str(gw["repo"]), cmds=["true"]),
                      "a")
    rec = J.update(gw["cfg"], rec["id"], status="failed", result=[
        {"name": "test-1", "ok": False, "infra": "oom", "duration_s": 1.0, "log": "/nope.log"}])
    assert AT.report(gw["cfg"], rec) == 1
    out = capsys.readouterr().out
    assert f"test-1: {AT.INFRA_LABELS['oom']} 1.0s" in out and "test-1: FAIL" not in out
    assert "(no log)" in out


def test_the_child_gets_the_jobs_own_tmpdir(gw, monkeypatch):
    seen = {}

    class Popen:
        pid = 4242

        def __init__(self, argv, **kw):
            seen.update(argv=argv, **kw)

    monkeypatch.undo()
    monkeypatch.setenv("TMPDIR", "/run/private")
    rec, _ = J.create(gw["cfg"], J.resolve(gw["cfg"], worktree=str(gw["repo"]), cmds=["true"]),
                      "a")
    monkeypatch.setattr(subprocess, "Popen", Popen)
    AT._spawn(gw["cfg"], rec["id"], 3.0)
    own = str(J.job_dir(gw["cfg"], rec["id"]) / "tmp")
    assert [seen["env"][k] for k in ("TMPDIR", "TMP", "TEMP")] == [own] * 3
    assert seen["start_new_session"] and Path(own).is_dir()
    assert seen["argv"][-5:] == ["gate", "_exec", rec["id"], "--wait-s", "3.0"]
    assert J.read(gw["cfg"], rec["id"])["pid"] == 4242


# ---- requester and slots --------------------------------------------------------------------

def test_a_campaign_job_has_the_campaign_requester_and_only_the_agent_token(gw, monkeypatch):
    monkeypatch.setenv("NW_CAMPAIGN", CID)
    monkeypatch.setenv("NW_RUN_ID", "001-implementer")
    assert _run(gw).exit_code == 0
    rec = J.read(gw["cfg"], "GATEJOB-0001")
    assert rec["requester"] == f"campaign:{CID}"
    assert (rec["kind"], rec["campaign"], rec["run_id"]) == ("agent", CID, "001-implementer")
    tokens = J.root(gw["cfg"]) / "tokens"
    assert [p.name for p in tokens.iterdir()] == ["agent"]
    monkeypatch.setenv("NW_RUN_ID", "002-implementer")
    assert _run(gw).exit_code == 0
    assert J.read(gw["cfg"], "GATEJOB-0002")["key"] != rec["key"]
    monkeypatch.setenv("NW_RUN_ID", "001-implementer")
    monkeypatch.setenv("NW_CAMPAIGN", "SPEC-0901-20261227-cd34")    # only the campaign differs
    assert _run(gw).exit_code == 0
    assert J.read(gw["cfg"], "GATEJOB-0003")["key"] != rec["key"]


@pytest.mark.parametrize("slots, cap", [(1, 1), (2, 1), (4, 3), (16, 4)])
def test_the_agent_line_never_covers_every_slot(tmp_path, slots, cap):
    cfg = {"data_dir": str(tmp_path / "data")}
    _workers(cfg, ("box", slots))
    assert J.agent_slots(cfg) == cap


def test_a_worker_in_cooldown_adds_no_agent_slots(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data")}
    _workers(cfg, ("box", 4), ("cold", 4))
    assert J.agent_slots(cfg) == 4
    RG.set_cooldown(cfg, "cold")
    assert J.agent_slots(cfg) == 3


def test_max_running_setting_and_bad_values(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data"),
           "agentic": {"gate_jobs": {"agent": {"max_running": 2, "wait_s": 5}}}}
    _workers(cfg, ("box", 16))
    assert J.agent_slots(cfg) == 2 and J.agent_settings(cfg)["wait_s"] == 5
    cfg["agentic"]["gate_jobs"]["agent"] = {"max_running": 0, "wait_s": "x"}
    assert J.agent_settings(cfg) == {"max_running": 4, "wait_s": 300.0}


def _agent_job(gw, monkeypatch, cmd, run="001-implementer", campaign=CID, pid=None):
    monkeypatch.setenv("NW_CAMPAIGN", campaign)
    monkeypatch.setenv("NW_RUN_ID", run)
    target = AT.resolve(gw["cfg"], cmds=[cmd], worktree=str(gw["repo"]))
    return J.create(gw["cfg"], target, f"campaign:{campaign}", pid=pid)[0]


def test_agent_jobs_take_no_requester_cap_and_leave_the_last_slot(gw, monkeypatch):
    cfg = gw["cfg"]
    cfg["agentic"]["gate_jobs"] = {"max_per_requester": 1, "max_slots": 1}
    _workers(cfg, ("box", 3))
    gw["b"]["block"] = threading.Event()
    recs = [_agent_job(gw, monkeypatch, f"echo {i}") for i in range(3)]
    done = {}
    threads = [threading.Thread(target=lambda r=r: done.setdefault(
        r["id"], J.execute(cfg, r["id"], wait_s=30, poll_s=0.05))) for r in recs[:2]]
    for t in threads:
        t.start()
    assert waits.until(lambda: len(gw["calls"]) == 2)
    third = J.execute(cfg, recs[2]["id"], wait_s=0.3, poll_s=0.05)
    assert third["status"] == "unavailable" and "agent token" in third["error"]
    assert len(gw["calls"]) == 2
    gw["b"]["block"].set()
    for t in threads:
        waits.join(t)
    assert [d["status"] for d in done.values()] == ["passed", "passed"]


def test_an_agent_job_yields_to_a_waiting_campaign_gate(gw, monkeypatch):
    cfg = gw["cfg"]
    rec = _agent_job(gw, monkeypatch, "true")
    marker = GS.slots_dir(cfg) / "waiting-C-2.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"campaign": "C-2", "pid": os.getpid()}))
    out = J.execute(cfg, rec["id"], wait_s=0.3, poll_s=0.05)
    assert out["status"] == "unavailable" and "worker gate slot" in out["error"]
    assert gw["calls"] == []


# ---- cleanup --------------------------------------------------------------------------------

@pytest.fixture
def sleepers():
    procs = []

    def start(*argv):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", *argv])
        procs.append(p)
        return p

    yield start
    for p in procs:
        p.kill()
        p.wait()


def _as_child(gw, sleepers, rec):
    """A sleeper with the command line of `rec`'s `_exec` child, recorded as its process."""
    proc = sleepers("_exec", rec["id"])
    return proc, J.update(gw["cfg"], rec["id"], pid=proc.pid)


def _jobs(gw, monkeypatch, sleepers):
    """Live jobs: two runs of CID, one run of another campaign, one `nw gate run` job."""
    out = {}
    for name, run, campaign in (("mine", "001-implementer", CID),
                                ("sibling", "002-conflict_resolver", CID),
                                ("other", "001-implementer", "SPEC-0901-20261227-cd34")):
        rec = _agent_job(gw, monkeypatch, f"echo {name}", run, campaign)
        out[name] = _as_child(gw, sleepers, rec)
    target = J.resolve(gw["cfg"], worktree=str(gw["repo"]), cmds=["true"])
    out["plain"] = _as_child(gw, sleepers, J.create(gw["cfg"], target, f"campaign:{CID}")[0])
    return out


def _campaign(cfg):
    S.create_campaign(cfg, {"id": CID, "spec_id": "SPEC-0900", "project": "demo",
                            "profile": "balanced", "state": "IMPLEMENTING",
                            "created_at": "2026-12-27T10:00:00-04:00",
                            "repo": {"base": "main", "worktree": "/nope", "branch": "nw/x"},
                            "counters": {"loops": 0, "runs": 0},
                            "cost": {"total_usd": 0.0, "cap_usd": 10.0}, "last_gate": None,
                            "park": None})


def _dead(proc) -> bool:
    return proc.poll() is not None


def test_removing_a_runs_tmpdir_cancels_that_runs_jobs_only(gw, monkeypatch, sleepers):
    cfg = gw["cfg"]
    _campaign(cfg)
    jobs = _jobs(gw, monkeypatch, sleepers)
    tmp = S.child_tmp(cfg, CID, "run-001-implementer", create=True)
    S.append_event(cfg, CID, "run.end", {
        "run_id": "001-implementer", "persona": "implementer", "ok": True, "exit_code": 0,
        "cost_usd": 0.0, "duration_s": 1.0, "is_error": False, "timed_out": False,
        "interrupted": False, "charged_usd": 0.0, "usage": {}, "session_id": None,
        "verdict_ok": True, "verdict": {}, "result_tail": ""})
    assert not tmp.exists()
    assert waits.until(lambda: _dead(jobs["mine"][0]))
    assert J.read(cfg, jobs["mine"][1]["id"])["cancel_requested"] is True
    for name in ("sibling", "other", "plain"):
        proc, rec = jobs[name]
        assert not _dead(proc), name
        assert "cancel_requested" not in J.read(cfg, rec["id"])


@pytest.mark.parametrize("end", sorted(S.TERMINAL_STATES))
def test_a_terminal_campaign_cancels_all_its_agent_jobs(gw, monkeypatch, sleepers, end):
    cfg = gw["cfg"]
    _campaign(cfg)
    jobs = _jobs(gw, monkeypatch, sleepers)
    Q._transition(cfg, S.read_state(cfg, CID), end, "test")
    assert waits.until(lambda: _dead(jobs["mine"][0]) and _dead(jobs["sibling"][0]))
    assert not _dead(jobs["other"][0]) and not _dead(jobs["plain"][0])


def test_a_reused_pid_is_flagged_but_not_signaled(gw, monkeypatch, sleepers):
    cfg = gw["cfg"]
    proc = sleepers("_exec", "GATEJOB-9999")            # some other process got the pid
    rec = _agent_job(gw, monkeypatch, "true", pid=proc.pid)
    assert J.cancel_agent_jobs(cfg, CID) == []
    assert J.read(cfg, rec["id"])["cancel_requested"] is True
    assert not _dead(proc)
    assert not J._runs_job(2 ** 30, rec["id"])          # no such process


def test_a_job_cancelled_before_it_started_runs_nothing(gw, monkeypatch):
    rec = _agent_job(gw, monkeypatch, "true")
    J.update(gw["cfg"], rec["id"], cancel_requested=True)
    out = J.execute(gw["cfg"], rec["id"], wait_s=5)
    assert out["status"] == "cancelled" and gw["calls"] == []


def test_cancel_leaves_ended_jobs_and_an_empty_campaign_alone(gw, monkeypatch, sleepers):
    cfg = gw["cfg"]
    proc, rec = _as_child(gw, sleepers, _agent_job(gw, monkeypatch, "true"))
    assert J.cancel_agent_jobs(cfg, "") == []
    J.update(cfg, rec["id"], status="passed")
    assert J.cancel_agent_jobs(cfg, CID) == []
    assert not _dead(proc) and "cancel_requested" not in J.read(cfg, rec["id"])
    J.update(cfg, rec["id"], status="running")
    assert J.cancel_agent_jobs(cfg, CID) == [rec["id"]]
    assert waits.until(lambda: _dead(proc))
    assert J.cancel_agent_jobs(cfg, CID) == []                     # its process is gone
