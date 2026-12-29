"""SPEC-0177: the committed `.nw/project.yaml` for nightwright itself loads under the SPEC-0170 loader
and declares the repo's DoD gates with merge-to-main."""
from pathlib import Path

from nightwright.agentic import dep_cache as DC
from nightwright.agentic import gate_agent_tests as AT
from nightwright.agentic import gate_groups as GG
from nightwright.agentic import gates as G
from nightwright.agentic import project as P
from nightwright.agentic import remote_gates as RG
from nightwright.agentic.events import settings as events_settings
import pytest
import yaml

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent


def test_dogfood_project_config_loads_and_names_the_gates():
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    assert doc["project"] == "Meta-Tools"
    assert doc["base"] == "main"
    gates = {g["name"]: g for g in doc["gates"]}
    suites = {"pytest": "fast-full", "pytest-tui": "tui", "pytest-integration": "integration",
              "pytest-remote": "remote"}                             # SPEC-0773
    assert set(gates) == {"pytest-affected", "spec-lint", "system-map",     # SPEC-0328, SPEC-0350
                          "docs-tests", *suites}                            # SPEC-0788
    assert gates["pytest"]["when"] == "close" and gates["pytest-affected"]["when"] == "loop"
    assert "spec-lint" not in {n for n, g in gates.items() if g.get("when")}   # always
    assert gates["pytest-affected"]["failed_first"] is True          # SPEC-0358
    assert "X=--exclude-marks=integration,tui,remote,perf" in gates["pytest-affected"]["cmd"]
    assert not doc.get("close", {}).get("force_full")              # SPEC-0359: no escape hatch
    # SPEC-0714: the close runs the suites in full, at once, each with its cadence job's command
    jobs = {j["name"]: j for j in doc["cadence"]}
    for name, job in suites.items():
        g = gates[name]
        assert g["cmd"] == jobs[job]["cmd"] and g["retry_cmd"] == jobs[job]["retry_cmd"]
        assert g["when"] == "close" and g["required"] and g["rerun_failing"] is True
        assert "reuse_from" not in g and g["paths"] == gates["pytest"]["paths"]
        assert "-x" not in g["cmd"].split()
    # SPEC-0773: perf stays schedule-only and the loop gate still excludes remote
    assert not [g for g in P.gates_for(doc, "close") if "-m perf" in g["cmd"]]
    assert jobs["perf"] == {"name": "perf", "cmd": "uv run pytest -q -n 0 -m perf",
                            "every_hours": 24, "timeout_s": 2400, "retries": 2,
                            "results": {"format": "pytest"}}
    remote = jobs["remote"]
    assert remote["resources"] == {"cpus": 12, "mem": "6G"} and remote["every_hours"] == 24
    assert remote["on_paths"] == [f"src/nightwright/agentic/{n}" for n in (
        "remote_*.py", "worker*.py", "pull_*.py", "gate_jobs.py")]
    lint, together = GG.steps(P.gates_for(doc, "close"))
    assert [g["name"] for g in lint] == ["spec-lint"]
    assert {g["name"] for g in together} == {"docs-tests", *suites}
    assert gates["pytest"]["required"] and gates["spec-lint"]["required"]
    assert "spec_lint.py" in gates["spec-lint"]["cmd"]
    assert "--write-ledger" in gates["spec-lint"]["cmd"]   # regenerate, then lint
    assert doc["merge"]["policy"] == "merge"
    assert doc["merge"]["base"] == "main"
    assert doc["merge"]["push_after_merge"] is False
    assert doc["worktrees"]["setup"] == ["uv sync"]          # SPEC-0368: textual is core
    assert "AGENTS.md" in doc["agents"]["context_files"]


def test_dogfood_project_config_resolves_through_the_registry(tmp_path):
    cfg = {"nw_checkout": str(ROOT), "outbox_targets": {}, "config_dir": str(tmp_path),
           "data_dir": str(tmp_path)}
    doc = P.project_config(cfg, "Meta-Tools")
    assert Path(doc["_path"]) == ROOT / ".nw" / "project.yaml"
    assert Path(doc["_root"]) == ROOT


def test_agentic_capability_doc_names_the_reuse_knobs():
    """SPEC-0359: the close-tier reuse knobs and the sentinel CLI are documented."""
    text = (ROOT / "docs" / "product" / "loop" / "close-reuse-and-sentinel.md").read_text()
    for needle in ("reuse_from", "close.force_full", "NW_CLOSE_FULL",
                   "nw queue sentinel run", "nw queue sentinel clear"):
        assert needle in text, needle


@pytest.mark.parametrize("knows", [True, False])
def test_loop_gate_passes_exclude_marks_only_to_a_tool_that_knows_it(tmp_path, knows):
    """SPEC-0490: a worktree branched before the flag keeps its old tool; the loop cmd must not
    hand it an argument it would reject (argparse exit 2)."""
    import os
    import subprocess
    import sys
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    cmd = {g["name"]: g for g in doc["gates"]}["pytest-affected"]["cmd"]
    (tmp_path / "tools").mkdir()
    flags = "--guards --exclude-marks" if knows else "--guards"
    (tmp_path / "tools" / "affected_tests.py").write_text(
        "import sys\n"
        f"if '--help' in sys.argv: print('usage: {flags}'); sys.exit(0)\n"
        "open('argv.txt', 'w').write(' '.join(sys.argv[1:]))\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "python3").symlink_to(sys.executable)
    r = subprocess.run(["sh", "-c", cmd], cwd=tmp_path, capture_output=True, text=True,
                       env={**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"})
    assert r.returncode == 0, r.stderr
    argv = (tmp_path / "argv.txt").read_text()
    assert argv.startswith("--guards ")
    assert ("--exclude-marks=integration,tui,remote,perf" in argv) is knows


def test_dogfood_cadence_declares_the_five_heavy_jobs():
    """SPEC-0493: the SPEC-0490 heavy tiers run on a cadence, each a marker selection."""
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    jobs = {j["name"]: j for j in doc["cadence"]}
    assert list(jobs) == ["fast-full", "integration", "tui", "remote", "perf"]
    assert '-m "not (integration or tui or remote or perf)"' in jobs["fast-full"]["cmd"]
    for m in ("integration", "tui", "remote", "perf"):
        assert jobs[m]["cmd"].endswith(f"-m {m}")
    assert (jobs["fast-full"]["every_n_merges"], jobs["fast-full"]["every_hours"]) == (5, 12)
    assert jobs["tui"]["every_n_merges"] == 10 and jobs["perf"]["every_hours"] == 24
    for j in jobs.values():
        assert j["timeout_s"] == 2400 and j["results"]["format"] == "pytest"
    assert P.path_matches(jobs["integration"]["on_paths"], "src/nightwright/agentic/queue.py")
    assert not P.path_matches(jobs["integration"]["on_paths"], "src/nightwright/agentic/cli.py")
    assert P.path_matches(jobs["remote"]["on_paths"], "src/nightwright/agentic/remote_gates.py")
    assert P.path_matches(jobs["tui"]["on_paths"], "src/nightwright/tui/app.py")
    assert "on_paths" not in jobs["perf"] and "on_paths" not in jobs["fast-full"]
    # SPEC-0654: a targeted then a full rerun, inside the remote job timeout
    budget = events_settings({})["gate_budget_s"]
    summary = {"failing": ["tests/test_x.py::test_a"], "failed": 1, "errors": 0}
    for j in jobs.values():
        assert j["retries"] == 2, j["name"]
        gate = P.cadence_gate(j)
        timeout = RG.job_timeout_s({}, [gate])
        assert budget + 3 * j["timeout_s"] <= timeout < RG.MAX_JOB_TIMEOUT_S, j["name"]
        assert G._targeted_ids(gate, summary, j["cmd"]) == summary["failing"], j["name"]
    retry = jobs["fast-full"]["retry_cmd"]
    assert '-m "not (integration or tui or remote or perf)"' in retry and "{failing}" in retry


def test_dogfood_integration_jobs_share_one_command_with_fine_scheduling():
    """SPEC-0980: the close gate and the cadence job hand tests out one at a time; a rerun is
    serial and has no scheduling option."""
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    gate = {g["name"]: g for g in doc["gates"]}["pytest-integration"]
    job = {j["name"]: j for j in doc["cadence"]}["integration"]
    assert gate["cmd"] == job["cmd"]
    assert "--maxschedchunk=1 " in gate["cmd"] and gate["cmd"].endswith("-m integration")
    for j in (gate, job):
        assert j["retry_cmd"] == "uv run pytest -q -n 0 -m integration {failing}"
        assert j["timeout_s"] == 2400
    assert (gate["resources"]["cpus"], gate["resources"]["mem"]) == (20, "10G")
    assert (job["resources"]["cpus"], job["resources"]["mem"]) == (24, "12G")


def test_dogfood_pytest_gates_size_xdist_from_their_allocation():
    """SPEC-0509: no fixed `-n 2` / `-n 4`: xdist workers come from NW_GATE_CPUS, and nothing
    sizes from the machine."""
    import re
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    gates = {g["name"]: g for g in doc["gates"]}
    for name in ("pytest-affected", "docs-tests", "pytest", "pytest-tui", "pytest-integration",
                 "pytest-remote"):
        cmd = gates[name]["cmd"]
        assert not re.search(r"-n [0-9]", cmd), (name, cmd)
        assert "NW_GATE_CPUS" in cmd, name
    assert P.config_warnings(doc) == []


def test_system_map_gate_is_loop_only_and_no_close_or_cadence_run_has_it():
    """SPEC-0788: a gap in the map sends an item back from the fix loop and never stops a merge."""
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    gate = {g["name"]: g for g in doc["gates"]}["system-map"]
    assert gate["when"] == "loop" and gate["required"] is True and "paths" not in gate
    assert "tools/system_map.py" in gate["cmd"]
    assert "system-map" not in {g["name"] for g in P.gates_for(doc, "close")}
    for cmd in [g["cmd"] for g in P.gates_for(doc, "close")] + [j["cmd"] for j in doc["cadence"]]:
        assert "system_map.py" not in cmd and "spec map" not in cmd, cmd


def _gate_sh(tmp_path, name):
    """Run gate `name`'s command in `tmp_path`, `python3` being this interpreter."""
    import os
    import subprocess
    import sys
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    cmd = {g["name"]: g for g in doc["gates"]}[name]["cmd"]
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    if not (bindir / "python3").exists():
        (bindir / "python3").symlink_to(sys.executable)
    return subprocess.run(["sh", "-c", cmd], cwd=tmp_path, capture_output=True, text=True,
                          env={**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"})


def test_system_map_gate_passes_without_the_tool_and_fails_with_it(tmp_path):
    assert _gate_sh(tmp_path, "system-map").returncode == 0     # a worktree branched earlier
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "system_map.py").write_text("raise SystemExit(1)\n")
    assert _gate_sh(tmp_path, "system-map").returncode == 1


@pytest.mark.parametrize("knows", [True, False])
def test_spec_lint_gate_passes_no_map_only_to_a_linter_that_knows_it(tmp_path, knows):
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "spec_lint.py").write_text(
        "import sys\n"
        f"if '--help' in sys.argv: print('usage: {'--no-map' if knows else '--base'}'); sys.exit(0)\n"
        "open('argv.txt', 'a').write(repr(sys.argv[1:]) + '\\n')\n")
    r = _gate_sh(tmp_path, "spec-lint")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "argv.txt").read_text().splitlines() == [
        "['--write-ledger']", "['--no-map']" if knows else "[]"]


def test_spec_lint_gate_still_fails_when_the_linter_does(tmp_path):
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "spec_lint.py").write_text(
        "import sys\nsys.exit(0 if len(sys.argv) > 1 else 1)\n")
    assert _gate_sh(tmp_path, "spec-lint").returncode == 1


# SPEC-0803, SPEC-0811: the block as the specs' Designs give it
_AGENT_TESTS = {
    "heavy": [
        "tests/test_dashboard_layout.py",
        "whole-suite or whole-tier pytest runs (no test files named), in single quotes: "
        "uv run pytest -q -n $(( ${NW_GATE_CPUS:-5} - 1 ))",
    ],
    "cache": {
        "install": ["uv sync"],
        "key": ["uv.lock", "pyproject.toml"],
        "toolchain": ["uv --version", "python3 --version"],
        "paths": [".venv"],
    },
    "resources": {"cpus": 16, "mem": "8G"},
    "timeout_s": 2400,
}


def test_dogfood_agent_tests_block_is_the_specs_and_sized_like_the_fast_suite_gate():
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    assert doc["agent_tests"] == _AGENT_TESTS      # no `setup`: with `cache`, no step
    assert P.config_warnings(doc) == []
    fast = {g["name"]: g for g in doc["gates"]}["pytest"]
    for key in ("resources", "timeout_s"):
        assert doc["agent_tests"][key] == fast[key], key


def test_dogfood_dependency_cache_installs_what_the_worktree_setup_does():
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    assert doc["agent_tests"]["cache"]["install"] == doc["worktrees"]["setup"]


def test_dogfood_dependency_cache_key_can_be_computed_in_the_repo_root(monkeypatch):
    """SPEC-0811: a missing key file or a failing toolchain command raises `Skip`, and then no
    job saves or reuses anything."""
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    monkeypatch.chdir(ROOT)
    assert DC.compute_key(doc["agent_tests"]["cache"])


def test_dogfood_heavy_test_paths_exist():
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    paths = [h for h in doc["agent_tests"]["heavy"] if h.startswith("tests/")]
    assert paths
    assert [h for h in paths if not (ROOT / h).is_file()] == []


@pytest.mark.parametrize("persona", ["implementer", "conflict_resolver"])
def test_dogfood_agents_are_told_both_heavy_entries(persona):
    doc = P.load_project_config(ROOT / ".nw" / "project.yaml")
    section = AT.prompt_section({"agentic": {"gate_jobs": {"enabled": True}}}, doc, persona)
    assert section is not None
    for entry in _AGENT_TESTS["heavy"]:
        assert f"- `{entry}`\n" in section, entry


def test_dogfood_agent_tests_left_the_other_settings_as_they_were():
    """SPEC-0803 added one block: gates, cadence, merge, worktree and agent settings are those
    committed before it. A later spec that changes one of them updates this pin. SPEC-0827 added
    the `post_merge_checks` key."""
    raw = yaml.safe_load((ROOT / ".nw" / "project.yaml").read_text(encoding="utf-8"))
    assert set(raw) == {"schema", "project", "base", "gates", "cadence", "agent_tests", "merge",
                        "worktrees", "agents", "post_merge_checks"}
    assert raw["post_merge_checks"] == {"enabled": True}
    assert [(g["name"], g.get("when"), g["timeout_s"], g.get("resources"), g["required"])
            for g in raw["gates"]] == [
        ("spec-lint", None, 120, None, True),
        ("system-map", "loop", 120, None, True),
        ("pytest-affected", "loop", 2400, {"cpus": 24, "mem": "12G"}, True),
        ("docs-tests", "close", 900, {"cpus": 3, "mem": "3G"}, True),
        ("pytest", "close", 2400, {"cpus": 16, "mem": "8G"}, True),
        ("pytest-tui", "close", 2400, {"cpus": 12, "mem": "6G"}, True),
        ("pytest-integration", "close", 2400, {"cpus": 20, "mem": "10G"}, True),
        ("pytest-remote", "close", 2400, {"cpus": 12, "mem": "6G"}, True),
    ]
    assert [(j["name"], j.get("every_n_merges"), j["every_hours"], j["timeout_s"],
             j.get("resources")) for j in raw["cadence"]] == [
        ("fast-full", 5, 12, 2400, {"cpus": 24, "mem": "12G"}),
        ("integration", 5, 24, 2400, {"cpus": 24, "mem": "12G"}),
        ("tui", 10, 24, 2400, {"cpus": 24, "mem": "12G"}),
        ("remote", None, 24, 2400, {"cpus": 12, "mem": "6G"}),
        ("perf", None, 24, 2400, None),
    ]
    assert raw["merge"] == {
        "policy": "merge", "base": "main", "push_after_merge": False, "delete_branch": True,
        "regenerate": [{"path": "docs/LEDGER.md",
                        "cmd": "python3 tools/spec_lint.py --write-ledger"}],
        "docs_only_paths": ["docs/design/", "docs/WORKFLOW.md"],
    }
    assert raw["worktrees"] == {"setup": ["uv sync"], "cleanup": "on_merge"}
    assert raw["agents"] == {
        "context_files": ["AGENTS.md", "docs/specs/SCHEMA.md"],
        "allowed_tools": ["Bash(uv run nw *)", "Bash(nw *)", "Bash(git status*)",
                          "Bash(git diff*)", "Bash(git log*)"],
    }
