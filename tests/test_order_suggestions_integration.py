"""SPEC-0741: facts from real campaigns, branches and worktrees, the setting layers, and
`nw queue order list`."""
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright import config as CFG
from nightwright import explore as EX
from nightwright import org_write as OW
from nightwright.agentic import forecast as FC
from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_facts as F
from nightwright.agentic import queue as Q
from nightwright.agentic import remainders as RM
from nightwright.agentic import store as S
from nightwright.cli import cli

from test_agentic_e2e import SPEC_ACCEPTED, _git, _write, make_cfg, make_repo, script, write_review
from test_forecast import history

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

    agentic["ordering"] = {"mode": "off"}               # a non-mapping overrides nothing on
    for bad in ("suggest", ["Meta-Tools"]):
        agentic["project_ordering"] = bad
        mode, (problem,) = F.mode_for(cfg, "Meta-Tools")
        assert mode == "off" and "not a mapping" in problem


def test_ids_hold_between_runs(env):
    cfg, repo = env
    spec_a = start(cfg, repo, "SPEC-0001")
    _write(spec_a, "src/new_mod.py", "x = 1\n")
    _git(spec_a, "add", "-A")
    _git(spec_a, "commit", "-q", "-m", "new module")
    assert O.compute(F.collect(cfg)) == O.compute(F.collect(cfg))


# ---- idea ids of spec campaigns ---------------------------------------------------------------

def name_in(repo, spec_file, text):
    path = repo / "docs" / "specs" / spec_file
    path.write_text(path.read_text() + text)


def share_a_file(repo, path="pyproject.toml"):
    for spec_file in ("0001-trivial.md", "0002-second.md"):
        name_in(repo, spec_file, f"\nTouches `{path}`.\n")


def specced_idea(cfg, spec_id, title="specced"):
    idea = OW.add_idea(cfg, title)[2]
    OW.set_property(cfg, Q._idea_task(cfg, idea), "SPEC", spec_id)
    return idea


def cid(cfg, spec_id):
    return campaign(cfg, spec_id)["id"]


def test_wait_on_a_spec_campaign_by_idea_id_is_never_reversed(env):
    cfg, repo = env
    share_a_file(repo)
    idea = specced_idea(cfg, "SPEC-0002")
    assert listing()["suggestions"]                     # 0002 would wait for 0001
    nw("after", cid(cfg, "SPEC-0001"), "--add", idea, "--yes")
    assert "idea" not in campaign(cfg, "SPEC-0002")
    assert F.collect(cfg)["campaigns"][cid(cfg, "SPEC-0002")]["aliases"] == [idea]
    assert listing()["suggestions"] == []


@pytest.mark.parametrize("by_idea", [True, False])
def test_waited_and_removed_waits_are_not_suggested(env, by_idea):
    cfg, repo = env
    share_a_file(repo)
    ref = specced_idea(cfg, "SPEC-0001") if by_idea else "SPEC-0001"
    b = cid(cfg, "SPEC-0002")
    (r,) = listing()["suggestions"]
    assert (r["target"], r["edit"]["add_wait"]["ref"]) == (b, "SPEC-0001")
    nw("after", b, "--add", ref, "--yes")
    assert listing()["suggestions"] == []
    nw("after", b, "--remove", ref, "--yes")            # by a person
    assert campaign(cfg, "SPEC-0002")["after_removed"]
    assert listing()["suggestions"] == []


@pytest.mark.parametrize("state", ["QUEUED", "MERGED"])
def test_parts_of_a_spec_campaign_waited_by_idea_id(env, state):
    cfg, repo = env
    part_idea = OW.add_idea(cfg, "slow path")[2]
    name_in(repo, "0001-trivial.md", PART.replace("- Slow", f"- {part_idea} — Slow"))
    name_in(repo, "0002-second.md", f"\nNeeds {part_idea}.\n")
    prereq = specced_idea(cfg, "SPEC-0001")
    d = cid(cfg, "SPEC-0002")
    nw("after", d, "--add", prereq, "--yes")
    set_state(cfg, "SPEC-0001", state)
    (r,) = listing()["suggestions"]
    assert (r["rule"], r["target"], r["edit"]["add_wait"]["ref"]) == (
        "incomplete_prereq", d, part_idea)
    assert "blocks until" in r["reason"]

    # the part queued as a spec campaign has one
    path = _write(repo, "docs/specs/0003-third.md",
                  SPEC_ACCEPTED.format(id="SPEC-0003", extra=""))
    write_review(cfg, path, "SPEC-0003")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "third spec")
    nw("add", "SPEC-0003", "--yes")
    OW.set_property(cfg, Q._idea_task(cfg, part_idea), "SPEC", "SPEC-0003")
    (r,) = listing()["suggestions"]
    assert r["edit"]["add_wait"]["ref"] == part_idea and "blocks until" not in r["reason"]

    nw("after", cid(cfg, "SPEC-0003"), "--add", "SPEC-0002", "--yes")     # it waits for D
    assert listing()["suggestions"] == []


# ---- facts from real campaigns ----------------------------------------------------------------

def test_depends_on_stops_a_cycle(env):
    cfg, repo = env
    share_a_file(repo)
    assert listing()["suggestions"]
    path = repo / "docs" / "specs" / "0001-trivial.md"
    path.write_text(path.read_text().replace("owner: t\n", "owner: t\ndepends_on: [SPEC-0002]\n"))
    assert F.collect(cfg)["campaigns"][cid(cfg, "SPEC-0001")]["depends_on"] == ["SPEC-0002"]
    assert listing()["suggestions"] == []


def test_regenerated_files_of_the_project_count_for_nothing(env):
    cfg, repo = env
    _write(repo, "gen.txt", "generated\n")
    _git(repo, "add", "gen.txt")
    _git(repo, "commit", "-q", "-m", "generated file")
    share_a_file(repo, "gen.txt")
    assert listing()["suggestions"]
    config = repo / ".nw" / "project.yaml"
    config.write_text(config.read_text().replace(
        "  remote: origin\n", "  remote: origin\n  regenerate: [{path: gen.txt, cmd: 'true'}]\n"))
    assert F.collect(cfg)["generated"] == {"Meta-Tools": ["gen.txt"]}
    assert listing()["suggestions"] == []


def test_part_with_a_campaign_and_part_that_is_met(env):
    cfg, repo = env
    part_idea = OW.add_idea(cfg, "slow path")[2]
    name_in(repo, "0001-trivial.md", PART.replace("- Slow", f"- {part_idea} — Slow"))
    name_in(repo, "0002-second.md", f"\nNeeds {part_idea}.\n")
    nw("after", cid(cfg, "SPEC-0002"), "--add", "SPEC-0001", "--yes")
    nw("add", part_idea, "--yes")
    (st,) = [s for s in S.list_campaigns(cfg) if Q._idea_id_of(s) == part_idea]
    (r,) = listing()["suggestions"]
    assert r["edit"]["add_wait"]["ref"] == part_idea and "blocks until" not in r["reason"]

    S.write_state(cfg, st["id"], {**st, "state": "MERGED"})
    (part,) = F.collect(cfg)["campaigns"][cid(cfg, "SPEC-0001")]["remainders"]
    assert part["built"] is True
    out = listing()
    assert out["suggestions"] == [] and out["notices"] == []


def test_idea_campaign_without_a_spec_is_matched_by_its_summary(env):
    cfg, repo = env
    name_in(repo, "0001-trivial.md", PART)
    idea = OW.add_idea(cfg, "report page")[2]
    EX.set_summary(cfg, idea, "Shows the slow path estimate.")
    nw("add", idea, "--yes")
    (st,) = [s for s in S.list_campaigns(cfg) if Q._idea_id_of(s) == idea]
    nw("after", st["id"], "--add", "SPEC-0001", "--yes")
    (note,) = listing()["notices"]
    assert note["target"] == st["id"] and "not filed" in note["reason"]


# ---- priority rules and estimates (SPEC-0749) -------------------------------------------------

def set_slots(cfg, n):
    cfg["agentic"]["profiles"]["balanced"]["slots"] = n


def add_third(cfg, repo):
    path = _write(repo, "docs/specs/0003-third.md",
                  SPEC_ACCEPTED.format(id="SPEC-0003", extra=""))
    write_review(cfg, path, "SPEC-0003")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "third spec")
    nw("add", "SPEC-0003", "--yes")
    return cid(cfg, "SPEC-0003")


def set_waiting(cfg, spec_id, resume_to="IMPLEMENTING", since="2026-12-01T10:00:00+00:00"):
    st = campaign(cfg, spec_id)
    S.write_state(cfg, st["id"], {**st, "state": "WAITING",
                                  "waiting": {"resume_to": resume_to, "since": since}})


def test_priority_suggestion_with_an_estimate_until_prioritized(env):
    cfg, repo = env
    set_slots(cfg, 1)
    history(cfg, project="Meta-Tools")                  # 100 minutes each, none cached yet
    first, second = cid(cfg, "SPEC-0001"), cid(cfg, "SPEC-0002")
    nw("prioritize", second, "3", "--for-human", "--yes")
    assert campaign(cfg, "SPEC-0002")["ordered"]

    facts = F.collect(cfg)
    entry = facts["campaigns"][second]
    assert facts["free_slots"] == 1
    assert (entry["duration"], entry["slot_item"], entry["for_human"],
            entry["priority_locked"]) == (6000, True, True, True)

    before, tree = snapshot(cfg), _git(repo, "status", "--porcelain")
    out = listing()
    text = nw("order", "list")
    assert snapshot(cfg) == before and _git(repo, "status", "--porcelain") == tree
    assert not FC.samples_path(cfg).exists()

    (r,) = out["suggestions"]
    assert (r["rule"], r["target"], r["other"]) == ("for_human_first", second, first)
    assert r["edit"] == {"prioritize": {"campaign": second, "priority": 2}}
    assert r["estimate"] == {"before_s": 12000, "after_s": 6000} and r["locked"] is True
    command = f"nw queue prioritize {second} 2"
    assert command in text and "estimate: 3h20m -> 1h40m" in text and "(locked)" in text

    nw(*command.split()[2:], "--yes")
    assert listing()["suggestions"] == []


def test_no_estimate_with_too_little_history(env):
    cfg, _repo = env
    nw("prioritize", cid(cfg, "SPEC-0002"), "3", "--for-human", "--yes")
    (r,) = listing()["suggestions"]
    assert r["rule"] == "for_human_first" and r["estimate"] is None
    assert "estimate: none" in nw("order")


def test_no_estimate_with_a_parked_chain_member(env):
    cfg, repo = env
    history(cfg, project="Meta-Tools")
    second = cid(cfg, "SPEC-0002")
    nw("after", add_third(cfg, repo), "--add", "SPEC-0002", "--yes")
    nw("prioritize", second, "3", "--for-human", "--yes")
    (r,) = [r for r in listing()["suggestions"] if r["target"] == second]
    assert r["estimate"] is not None
    set_state(cfg, "SPEC-0003", "PARKED")
    facts = F.collect(cfg)["campaigns"][cid(cfg, "SPEC-0003")]
    assert facts["duration"] is None and facts["slot_item"] is False
    (r,) = [r for r in listing()["suggestions"] if r["target"] == second]
    assert r["estimate"] is None


def test_slot_items_and_free_slots_from_real_states(env):
    cfg, repo = env
    set_slots(cfg, 2)
    third = add_third(cfg, repo)
    first, second = cid(cfg, "SPEC-0001"), cid(cfg, "SPEC-0002")

    def collected():
        facts = F.collect(cfg)
        return ({c: facts["campaigns"][c]["slot_item"] for c in (first, second, third)},
                facts["free_slots"])

    assert collected() == ({first: True, second: True, third: True}, 2)
    nw("after", second, "--add", "SPEC-0001", "--yes")                  # an unmet wait
    set_waiting(cfg, "SPEC-0003", resume_to="GATING")
    assert collected() == ({first: True, second: False, third: False}, 2)
    set_waiting(cfg, "SPEC-0003", resume_to="REVIEWING")
    assert collected() == ({first: True, second: False, third: True}, 2)
    set_state(cfg, "SPEC-0001", "IMPLEMENTING")                         # holds a slot
    assert collected() == ({first: False, second: False, third: True}, 1)
    set_state(cfg, "SPEC-0001", "GATING")                               # holds none
    assert collected()[1] == 2
    set_state(cfg, "SPEC-0001", "IMPLEMENTING")
    set_state(cfg, "SPEC-0003", "REVIEWING")
    set_slots(cfg, 1)                                                   # more running than slots
    assert collected()[1] == 0


def test_passed_campaigns_follow_the_slot_order_of_waiting_ones(env):
    """WAITING ones are ahead of a QUEUED one of equal priority, the longest waiting first."""
    cfg, repo = env
    third = add_third(cfg, repo)                                        # the newest of the three
    first, second = cid(cfg, "SPEC-0001"), cid(cfg, "SPEC-0002")
    set_waiting(cfg, "SPEC-0001", since="2026-12-02T10:00:00+00:00")
    set_waiting(cfg, "SPEC-0003", since="2026-12-01T10:00:00+00:00")
    nw("prioritize", second, "3", "--for-human", "--yes")

    (r,) = listing()["suggestions"]
    assert (r["rule"], r["target"], r["other"]) == ("for_human_first", second, third)
    assert r["edit"] == {"prioritize": {"campaign": second, "priority": 2}}
    assert r["reason"].endswith(f"goes ahead of {third}, {first}")


def test_wait_estimate_from_the_real_schedule(env):
    cfg, repo = env
    set_slots(cfg, 2)
    history(cfg, project="Meta-Tools")                  # 100 minutes each
    share_a_file(repo)
    (r,) = listing()["suggestions"]
    assert (r["rule"], r["target"]) == ("add_wait", cid(cfg, "SPEC-0002"))
    # both run at once now; with the wait the second starts when the first ends
    assert r["estimate"] == {"before_s": 6000, "after_s": 12000}
    assert "estimate: 1h40m -> 3h20m" in nw("order")
