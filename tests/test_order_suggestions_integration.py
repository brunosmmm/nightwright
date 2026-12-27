"""SPEC-0741: facts from real campaigns, branches and worktrees, the setting layers, and
`nw queue order list`."""
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright import config as CFG
from nightwright import org_write as OW
from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_facts as F
from nightwright.agentic import queue as Q
from nightwright.agentic import remainders as RM
from nightwright.agentic import store as S
from nightwright.cli import cli

from test_agentic_e2e import SPEC_ACCEPTED, _git, _write, make_cfg, make_repo, script, write_review

pytestmark = pytest.mark.integration

PART = "\n## Split remainders\n\n- Slow path estimate — the estimate (needs: this)\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """SPEC-0001 and SPEC-0002 queued; 0002's text names a file the base has and one it lacks."""
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    path = _write(repo, "docs/specs/0002-second.md",
                  SPEC_ACCEPTED.format(id="SPEC-0002", extra="")
                  + "\n## Design\n\nCalls `src/new_mod.py`.\n")
    write_review(cfg, path, "SPEC-0002")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "second spec")
    for spec in ("SPEC-0001", "SPEC-0002"):
        nw("add", spec, "--yes")
    return cfg, repo


def nw(*args):
    r = CliRunner().invoke(cli, ["queue", *args])
    assert r.exit_code == 0, r.output
    return r.output


def campaign(cfg, spec_id):
    (st,) = S.list_campaigns(cfg, spec_id=spec_id, include_terminal=True)
    return st


def set_state(cfg, spec_id, state):
    st = campaign(cfg, spec_id)
    S.write_state(cfg, st["id"], {**st, "state": state})


def start(cfg, repo, spec_id):
    """Open the campaign's planned branch and worktree."""
    where = campaign(cfg, spec_id)["repo"]
    _git(repo, "worktree", "add", "-q", "-b", where["branch"], where["worktree"], "main")
    set_state(cfg, spec_id, "IMPLEMENTING")
    return Path(where["worktree"])


def listing(*args):
    return json.loads(nw("order", "list", "--json", *args))


def snapshot(cfg):
    return {str(p): (p.stat().st_mtime_ns, p.read_bytes())
            for p in Path(cfg["data_dir"]).rglob("*") if p.is_file()}


def test_needed_file_from_a_branch_is_listed_and_goes_once_waited(env):
    cfg, repo = env
    tree = start(cfg, repo, "SPEC-0001")
    _write(tree, "src/new_mod.py", "x = 1\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "new module")
    a, b = campaign(cfg, "SPEC-0001")["id"], campaign(cfg, "SPEC-0002")["id"]

    facts = F.collect(cfg)["campaigns"]
    assert facts[a]["added"] == ["src/new_mod.py"] and facts[b]["named"] == ["src/new_mod.py"]

    before = snapshot(cfg)
    out = listing()
    text = nw("order")
    assert nw("order", "list") == text
    assert snapshot(cfg) == before

    (r,) = out["suggestions"]
    assert out["schema"] == "nw.queue.order.v1" and out["notices"] == []
    assert (r["rule"], r["target"], r["other"]) == ("add_wait", b, "SPEC-0001")
    command = f"nw queue after {b} --add SPEC-0001"
    assert r["id"] in text and command in text and "src/new_mod.py" in text
    assert listing("--project", "Meta-Tools")["suggestions"] == [r]
    assert listing("--project", "Elsewhere")["suggestions"] == []

    nw(*command.split()[2:], "--yes")
    assert listing()["suggestions"] == []


@pytest.mark.parametrize("merged", [False, True])
def test_prerequisite_remainders(env, merged):
    cfg, repo = env
    idea = OW.add_idea(cfg, "slow path")[2]
    spec_b = repo / "docs" / "specs" / "0002-second.md"
    spec_b.write_text(spec_b.read_text() + f"\nNeeds {idea}.\n")
    a = campaign(cfg, "SPEC-0001")["id"]
    nw("after", campaign(cfg, "SPEC-0002")["id"], "--add", "SPEC-0001", "--yes")
    if merged:                              # the base spec, with the line the close step stamped
        spec_a = repo / "docs" / "specs" / "0001-trivial.md"
        spec_a.write_text(spec_a.read_text() + PART.replace("- Slow", f"- {idea} — Slow"))
        set_state(cfg, "SPEC-0001", "MERGED")
    else:                                   # an uncommitted, unfiled line in the worktree spec
        spec_a = start(cfg, repo, "SPEC-0001") / "docs" / "specs" / "0001-trivial.md"
        spec_a.write_text(spec_a.read_text() + PART)
        (part,) = F.collect(cfg)["campaigns"][a]["remainders"]
        assert part["ref"] is None
        record = S.campaign_dir(cfg, a) / RM.RECORD
        record.write_text(json.dumps(
            {"parts": {"slow path estimate": {"title": "Slow path estimate", "idea_id": idea}}}))

    (part,) = F.collect(cfg)["campaigns"][a]["remainders"]
    assert (part["ref"], part["campaign"], part["built"]) == (idea, None, False)
    (r,) = listing()["suggestions"]
    assert (r["rule"], r["edit"]["add_wait"]["ref"]) == ("incomplete_prereq", idea)
    assert "blocks until it is queued" in r["reason"]


def test_unfiled_part_leaves_readiness_alone(env):
    cfg, repo = env
    spec_b = repo / "docs" / "specs" / "0002-second.md"
    spec_b.write_text(spec_b.read_text() + "\nNeeds the slow path estimate.\n")
    nw("after", campaign(cfg, "SPEC-0002")["id"], "--add", "SPEC-0001", "--yes")
    spec_a = start(cfg, repo, "SPEC-0001") / "docs" / "specs" / "0001-trivial.md"
    spec_a.write_text(spec_a.read_text() + PART)
    before = Q.backlog_readiness(cfg, campaign(cfg, "SPEC-0002"))
    out = listing()
    assert out["suggestions"] == []
    (note,) = out["notices"]
    assert "not filed" in note["reason"]
    assert "notices:" in nw("order")
    assert Q.backlog_readiness(cfg, campaign(cfg, "SPEC-0002")) == before


def test_setting_layers(env, tmp_path, monkeypatch):
    cfg, repo = env
    start(cfg, repo, "SPEC-0001")
    spec_b = repo / "docs" / "specs" / "0002-second.md"
    spec_b.write_text(spec_b.read_text() + "\nAlso `src/new_mod.py` and `pyproject.toml`.\n")
    tree = Path(campaign(cfg, "SPEC-0001")["repo"]["worktree"])
    _write(tree, "pyproject.toml", "[project]\nname='nw2'\n")
    _git(tree, "commit", "-q", "-a", "-m", "touch")
    assert CFG.DEFAULT_CONFIG["agentic"]["ordering"] == {"mode": "suggest"}
    assert F.mode_for(cfg, "Meta-Tools") == ("suggest", []) and listing()["suggestions"]

    # the repo's own config is never read
    project_yaml = repo / ".nw" / "project.yaml"
    original = project_yaml.read_text()
    project_yaml.write_text(original + "ordering: {mode: off}\n")
    assert F.mode_for(cfg, "Meta-Tools") == ("suggest", [])
    project_yaml.write_text(original)

    agentic = cfg["agentic"]
    agentic["ordering"] = {"mode": False}               # a bare YAML `off`
    assert F.mode_for(cfg, "Meta-Tools") == ("off", [])
    assert listing() == {"schema": "nw.queue.order.v1", "problems": [], "suggestions": [],
                         "notices": []}
    agentic["project_ordering"] = {"Meta-Tools": {"mode": "suggest"}}
    assert listing()["suggestions"]
    agentic["ordering"] = {"mode": "suggest"}
    agentic["project_ordering"] = {"Meta-Tools": {"mode": "auto"}}
    out = listing()
    assert out["suggestions"] == [] and "'auto'" in out["problems"][0]
    assert "setting: agentic.project_ordering.Meta-Tools.mode" in nw("order")


def test_ids_hold_between_runs(env):
    cfg, repo = env
    spec_a = start(cfg, repo, "SPEC-0001")
    _write(spec_a, "src/new_mod.py", "x = 1\n")
    _git(spec_a, "add", "-A")
    _git(spec_a, "commit", "-q", "-m", "new module")
    assert O.compute(F.collect(cfg)) == O.compute(F.collect(cfg))
