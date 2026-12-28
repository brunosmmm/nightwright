"""SPEC-0741: facts from real campaigns, branches and worktrees, the setting layers, and
`nw queue order list`; SPEC-0751: the record, `apply`, `dismiss`, `stats` and the tick."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nightwright import completion as C
from nightwright import config as CFG
from nightwright import explore as EX
from nightwright import org_write as OW
from nightwright.agentic import forecast as FC
from nightwright.agentic import ordering as O
from nightwright.agentic import events as E
from nightwright.agentic import ordering_facts as F
from nightwright.agentic import ordering_store as ST
from nightwright.agentic import queue as Q
from nightwright.agentic import quiet as QT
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
                         "notices": [], "changes": []}       # `changes`: SPEC-0809
    agentic["project_ordering"] = {"Meta-Tools": {"mode": "suggest"}}
    assert listing()["suggestions"]
    agentic["ordering"] = {"mode": "suggest"}
    agentic["project_ordering"] = {"Meta-Tools": {"mode": "always"}}     # `auto` is a mode since SPEC-0809
    out = listing()
    assert out["suggestions"] == [] and "'always'" in out["problems"][0]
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


# ---- SPEC-0751: the record, apply, dismiss, stats ----------------------------------------------

def needed(env, state="IMPLEMENTING", *, also=()):
    """0001 (in `state`) adds the file 0002 names: `(cfg, repo, a, b, its worktree)`."""
    cfg, repo = env
    tree = start(cfg, repo, "SPEC-0001")
    for path in ("src/new_mod.py", *also):
        _write(tree, path, "x = 1\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "new module")
    set_state(cfg, "SPEC-0001", state)
    return cfg, repo, campaign(cfg, "SPEC-0001")["id"], campaign(cfg, "SPEC-0002")["id"], tree


def order(*args, code=0):
    r = CliRunner().invoke(cli, ["queue", "order", *args])
    assert r.exit_code == code, r.output
    return r.output


def the_id(kind="suggestions"):
    (row,) = listing()[kind]
    return row["id"]


def after_of(cfg):
    return campaign(cfg, "SPEC-0002").get("after") or []


def record(cfg):
    return json.loads(ST.record_path(cfg).read_text(encoding="utf-8"))


def made(rid, target, edit, **kw):
    return {"id": rid, "rule": "hand", "project": Q.INTERNAL_PROJECT, "target": target,
            "other": None, "edit": edit, "reason": "because", "never_automatic": False, **kw}


def computes(monkeypatch, *suggestions, notices=()):
    monkeypatch.setattr(O, "compute", lambda facts, schedule=None: {"suggestions": list(suggestions),
                                                     "notices": list(notices)})


def test_apply_dry_run_writes_nothing(env):
    cfg, *_ = needed(env)
    rid = the_id()
    before = snapshot(cfg)
    out = order("apply")
    assert rid in out and "would apply" in out and "nothing written" in out
    assert snapshot(cfg) == before
    assert not ST.record_path(cfg).exists() and not after_of(cfg)


@pytest.mark.parametrize("by", ["human", "conductor"])
def test_apply_records_who_and_why(env, by):
    cfg, _repo, _a, b, _tree = needed(env)
    rid = the_id()
    out = json.loads(order("apply", "--yes", "--json",
                           *([] if by == "human" else ["--by", by])))
    assert [i["status"] for i in out["items"]] == ["applied"]
    (wait,) = after_of(cfg)
    assert wait["by"] == by and wait["why"].startswith(f"order suggestion {rid}: ")
    assert wait["for_human"] is False
    entry = record(cfg)["entries"][rid]
    assert (entry["status"], entry["by"], entry["result"]["target"]) == ("applied", by, b)
    assert "no suggestions" in order("apply", "--yes")


def test_apply_a_priority_edit(env, monkeypatch):
    cfg, *_ = env
    b = campaign(cfg, "SPEC-0002")["id"]
    computes(monkeypatch, made("p1", b, {"prioritize": {"campaign": b, "priority": 1}}))
    order("apply", "p1", "--yes", "--by", "conductor", "--why", "urgent")
    st = campaign(cfg, "SPEC-0002")
    assert st["priority"] == 1 and st["priority_set"]["why"] == "urgent"
    assert st["priority_set"]["by"] == "conductor"
    assert record(cfg)["entries"]["p1"]["status"] == "applied"


def test_apply_for_human_is_recorded_on_both_edits(env, monkeypatch):
    cfg, *_ = needed(env)
    b = campaign(cfg, "SPEC-0002")["id"]
    order("apply", the_id(), "--yes", "--by", "conductor", "--for-human")
    (wait,) = after_of(cfg)
    assert wait["by"] == "conductor" and wait["for_human"] is True
    computes(monkeypatch, made("p1", b, {"prioritize": {"campaign": b, "priority": 1}}))
    order("apply", "p1", "--yes", "--by", "conductor", "--for-human")
    assert campaign(cfg, "SPEC-0002")["priority_set"]["for_human"] is True


@pytest.mark.parametrize("status", ["applied", "expired"])
def test_apply_refuses_a_recorded_id_that_is_no_longer_current(env, status):
    cfg, *_ = needed(env)
    rid = the_id()
    if status == "applied":
        order("apply", rid, "--yes")
    else:
        ST.refresh(cfg)
        set_state(cfg, "SPEC-0001", "MERGED")
    before = after_of(cfg)
    out = order("apply", rid, "--yes", code=1)
    assert "no longer a current suggestion" in out
    assert after_of(cfg) == before and record(cfg)["entries"][rid]["status"] == status
    if status == "expired":
        assert "it is expired" in order("dismiss", rid, code=1)
        assert record(cfg)["entries"][rid]["status"] == "expired"


def test_apply_project_leaves_other_projects_alone(env, monkeypatch):
    cfg, *_ = env
    a, b = campaign(cfg, "SPEC-0001")["id"], campaign(cfg, "SPEC-0002")["id"]
    old = Q._priority(campaign(cfg, "SPEC-0001"))
    computes(monkeypatch,
             made("theirs", a, {"prioritize": {"campaign": a, "priority": 1}}, project="Other"),
             made("mine", b, {"prioritize": {"campaign": b, "priority": 1}}))
    out = json.loads(order("apply", "--project", Q.INTERNAL_PROJECT, "--yes", "--json"))
    assert [(i["id"], i["status"]) for i in out["items"]] == [("mine", "applied")]
    assert campaign(cfg, "SPEC-0002")["priority"] == 1
    refused = order("apply", "theirs", "--project", Q.INTERNAL_PROJECT, "--yes", code=1)
    assert f"not a suggestion of {Q.INTERNAL_PROJECT}" in refused
    assert Q._priority(campaign(cfg, "SPEC-0001")) == old != 1
    assert record(cfg)["entries"]["theirs"]["status"] == "open"


def test_apply_and_dismiss_write_under_the_lock(env, monkeypatch):
    cfg, *_ = needed(env)
    rid = the_id()
    held, real = [], ST._save

    def save(cfg, rec):
        with ST._locked(cfg, wait=False) as free:
            held.append(not free)
        real(cfg, rec)

    monkeypatch.setattr(ST, "_save", save)
    order("apply", rid, "--yes")                 # the refresh's write, then the applied one
    order("dismiss", "nothing", code=1)          # the refresh's write, then the dismissal's
    assert held == [True] * 4


def test_stats_counts_each_rule_apart(env, monkeypatch):
    cfg, *_ = env
    b = campaign(cfg, "SPEC-0002")["id"]
    computes(monkeypatch, made("x", b, {}, rule="one"), made("y", b, {}, rule="two"),
             made("z", b, {}, rule="two"))
    order("dismiss", "z")
    out = json.loads(order("stats", "--json"))
    none = {"open": 0, "applied": 0, "dismissed": 0, "expired": 0}
    assert out["rules"] == {"one": {**none, "open": 1},
                            "two": {**none, "open": 1, "dismissed": 1}}
    assert out["totals"] == {**none, "open": 2, "dismissed": 1}
    text = order("stats")
    assert "one  open 1" in text and "two  open 1" in text and "total  open 2" in text


def test_bulk_apply_keeps_a_priority_a_person_set_during_the_recompute(env, monkeypatch):
    cfg, *_ = env
    b = campaign(cfg, "SPEC-0002")["id"]

    def compute(facts, schedule=None):
        # the person's command lands after the facts are read, so the result says unlocked
        if not campaign(cfg, "SPEC-0002").get("priority_set"):
            Q.apply_prioritize(cfg, Q.plan_prioritize(cfg, b, 2, by="human"))
        return {"notices": [], "suggestions": [
            made("p1", b, {"prioritize": {"campaign": b, "priority": 1}}, locked=False)]}

    monkeypatch.setattr(O, "compute", compute)
    out = json.loads(order("apply", "--yes", "--json", "--by", "conductor"))
    assert [(i["status"], i["reason"]) for i in out["items"]] == [
        ("skipped", "locked; name its id to apply it")]
    st = campaign(cfg, "SPEC-0002")
    assert (st["priority"], st["priority_set"]["by"]) == (2, "human")
    assert record(cfg)["entries"]["p1"]["status"] == "open"
    order("apply", "p1", "--yes", "--by", "conductor")        # a named id still applies
    assert campaign(cfg, "SPEC-0002")["priority"] == 1


def test_apply_refusals_do_not_stop_the_others(env, monkeypatch):
    cfg, *_ = env
    a, b = campaign(cfg, "SPEC-0001")["id"], campaign(cfg, "SPEC-0002")["id"]
    set_state(cfg, "SPEC-0001", "PARKED")          # apply_after alone would take it
    computes(monkeypatch,
             made("busy", a, {"add_wait": {"campaign": a, "ref": "SPEC-0002"}}),
             made("odd", b, {"remove_wait": {"campaign": b}}),
             made("held", b, {"prioritize": {"campaign": b, "priority": 2}}, locked=True),
             made("good", b, {"prioritize": {"campaign": b, "priority": 1}}),
             notices=[made("note", b, None)])
    out = json.loads(order("apply", "busy", "odd", "note", "nothing", "good", "--yes", "--json",
                           code=1))
    got = {i["id"]: (i["status"], i.get("reason", "")) for i in out["items"]}
    assert got["busy"][0] == "refused" and "only QUEUED" in got["busy"][1]
    assert got["odd"][0] == "refused" and "unknown edit" in got["odd"][1]
    assert got["note"] == ("refused", "a notice has no edit to apply")
    assert got["nothing"] == ("refused", "unknown id") and got["good"][0] == "applied"
    assert campaign(cfg, "SPEC-0002")["priority"] == 1
    assert not campaign(cfg, "SPEC-0001").get("after")
    out = json.loads(order("apply", "--json", code=1))
    assert {i["id"]: i["status"] for i in out["items"]}["held"] == "skipped"


def test_bulk_apply_skips_never_automatic_and_a_named_id_applies_it(env):
    cfg, *_ = needed(env, "PARKED")
    rid = the_id()
    assert "skipped: never automatic" in order("apply", "--yes")
    assert not after_of(cfg) and record(cfg)["entries"][rid]["status"] == "open"
    assert "applied" in order("apply", rid, "--yes") and after_of(cfg)


def test_dismiss_stays_until_the_facts_change(env):
    cfg, repo, _a, _b, tree = needed(env)
    rid = the_id()
    assert "dismissed" in order("dismiss", rid, "--by", "conductor")
    assert record(cfg)["entries"][rid]["by"] == "conductor"
    assert listing()["suggestions"] == [] and "no suggestions" in order("apply", "--yes")
    assert not after_of(cfg) and record(cfg)["entries"][rid]["status"] == "dismissed"
    assert "already dismissed" in order("dismiss", rid)
    assert "unknown id" in order("dismiss", "nothing", rid, code=1)
    assert "dismissed" in order("apply", rid, code=1)

    _write(tree, "src/other_mod.py", "y = 2\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "another module")
    spec = Path(repo) / "docs/specs/0002-second.md"
    spec.write_text(spec.read_text() + "\nAlso `src/other_mod.py`.\n")
    assert the_id() != rid


def noticed(env):
    """0001 (parked) and 0002 change the same file, which makes a notice: `cfg`."""
    cfg, repo = env
    spec = Path(repo) / "docs/specs/0002-second.md"
    spec.write_text(spec.read_text() + "\nEdits `pyproject.toml`.\n")
    tree = start(cfg, repo, "SPEC-0001")
    _write(tree, "pyproject.toml", (tree / "pyproject.toml").read_text() + "\n# x\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "shared file")
    set_state(cfg, "SPEC-0001", "PARKED")
    return cfg


def test_open_ids_complete(env):
    cfg = noticed(env)
    ctx = SimpleNamespace(obj=cfg, parent=None)

    def completed():
        return [item.value for item in C.complete_order_result_id(ctx, None, "")]

    assert completed() == []
    rid = the_id("notices")
    ST.refresh(cfg)
    assert completed() == [rid]
    order("dismiss", rid)
    assert completed() == []


def test_dismiss_a_notice_and_stats(env):
    cfg = noticed(env)
    assert "total  open 0  applied 0  dismissed 0  expired 0" in order("stats")
    assert not ST.record_path(cfg).exists()
    rid = the_id("notices")
    order("dismiss", rid)
    assert listing()["notices"] == []
    assert "add_wait  open 0  applied 0  dismissed 1  expired 0" in order("stats")
    out = json.loads(order("stats", "--json"))
    assert out["totals"] == out["rules"]["add_wait"] == {
        "open": 0, "applied": 0, "dismissed": 1, "expired": 0}
    assert json.loads(order("stats", "--project", "Other", "--json"))["rules"] == {}


@pytest.mark.parametrize("content", [
    "{not json", '{"schema": "other", "watched": [], "entries": {}}'])
def test_a_corrupt_record_is_left_as_it_is(env, content):
    cfg, *_ = needed(env)
    path = ST.record_path(cfg)
    path.write_text(content)
    out = order("list")
    assert "order record unreadable" in out and str(path) in out and "add_wait" in out
    for args in (["apply", "--yes"], ["dismiss", "x"], ["stats"]):
        assert str(path) in order(*args, code=1)
    with pytest.raises(ST.RecordError):
        ST.refresh(cfg)
    assert path.read_text() == content and not after_of(cfg)


# ---- SPEC-0751: the tick -----------------------------------------------------------------------

@pytest.fixture
def collects(monkeypatch):
    calls, real = [], F.gather
    monkeypatch.setattr(F, "gather", lambda cfg, **kw: (calls.append(1), real(cfg, **kw))[1])
    return calls


def events(cfg):
    return E.read_since(cfg, 0, types=["order_suggested"])


def journaled(cfg, kind):
    path = S.agentic_dir(cfg) / "runner.jsonl"
    lines = path.read_text().splitlines() if path.is_file() else []
    return [row for row in map(json.loads, lines) if kind in (row.get("kind"), row.get("type"),
                                                              row.get("event"))]


def test_tick_refreshes_only_after_a_change(env, collects):
    cfg, _repo, a, b, _tree = needed(env, "PARKED")
    Q.tick(cfg, admit=False)
    (ev,) = events(cfg)
    assert (ev["campaign"], ev["project"], ev["by"]) == (b, Q.INTERNAL_PROJECT, "nw")
    assert ev["data"]["kind"] == "suggestion" and ev["data"]["rule"] == "add_wait"
    assert QT.classify(cfg, ev, None) == "hold"
    assert not after_of(cfg) and campaign(cfg, "SPEC-0002")["state"] == "QUEUED"
    collects.clear()
    Q.tick(cfg, admit=False)
    assert not collects

    set_state(cfg, "SPEC-0001", "MERGED")          # a merge
    Q.tick(cfg, admit=False)
    rid = ev["data"]["result_id"]
    assert collects and record(cfg)["entries"][rid]["status"] == "expired"
    set_state(cfg, "SPEC-0001", "PARKED")          # it returns: no second event
    Q.tick(cfg, admit=False)
    assert record(cfg)["entries"][rid]["status"] == "open" and len(events(cfg)) == 1


def test_tick_sees_a_split_part_queued_at_its_end(env, collects, monkeypatch):
    cfg, _repo, a, _b, _tree = needed(env, "PARKED")
    Q.tick(cfg, admit=False)
    collects.clear()

    def queues_a_part(cfg):
        RM._save(cfg, a, {"parts": {"x": {"title": "x"}}})
        return []

    monkeypatch.setattr(RM, "settle_remainders", queues_a_part)
    Q.tick(cfg, admit=False)
    assert len(collects) == 1


def test_tick_refreshes_before_it_admits(env, monkeypatch):
    cfg, *_ = needed(env, "PARKED")
    seen, real = [], Q._transition

    def transition(cfg, state, to, reason, **kw):
        if reason == "admitted":
            seen.append(len(events(cfg)))
        return real(cfg, state, to, reason, **kw)

    monkeypatch.setattr(Q, "_transition", transition)
    pool = Q.StepPool()
    try:
        Q.tick(cfg, pool=pool)
    finally:
        pool.wait_all()
        pool.shutdown()
    # once admitted 0002 gets no result, so only a refresh ahead of admission can have one
    assert seen == [1]


def test_a_new_notice_raises_one_event(env):
    cfg = noticed(env)
    ST.refresh(cfg)
    (ev,) = events(cfg)
    assert ev["data"]["kind"] == "notice"
    assert ev["campaign"] == campaign(cfg, "SPEC-0002")["id"]
    ST.refresh(cfg)
    assert len(events(cfg)) == 1


def test_change_key_moves_with_each_input(env):
    cfg, repo = env
    keys = [ST.change_key(cfg)]

    def moved():
        keys.append(ST.change_key(cfg))
        return keys[-1] != keys[-2]

    def edit(**values):
        st = campaign(cfg, "SPEC-0002")
        S.write_state(cfg, st["id"], {**st, **values})

    assert not moved()
    edit(priority=1)
    assert moved()
    edit(priority_set={"by": "human"})
    assert moved()
    edit(after=[{"ref": "SPEC-0001", "kind": "spec"}])
    assert moved()
    edit(after_removed=[{"ref": "SPEC-0009"}])
    assert moved()
    cfg["agentic"]["ordering"] = {"mode": "off"}
    assert moved()
    cfg["agentic"]["project_ordering"] = {Q.INTERNAL_PROJECT: {"mode": "suggest"}}
    assert moved()
    _write(repo, "src/on_main.py", "x = 1\n")
    _git(repo, "add", "src/on_main.py")
    _git(repo, "commit", "-q", "-m", "base moves")
    assert moved()


def test_tick_skips_a_held_lock(env, collects):
    cfg, *_ = needed(env, "PARKED")
    with ST._locked(cfg):
        Q.tick(cfg, admit=False)
    assert not collects and not events(cfg)
    Q.tick(cfg, admit=False)
    assert collects and len(events(cfg)) == 1


def test_a_failing_ordering_leaves_admission_and_is_journaled_once(env, monkeypatch):
    cfg, *_ = env

    def boom(cfg, **kw):
        raise RuntimeError("no facts")

    monkeypatch.setattr(F, "gather", boom)
    monkeypatch.setattr(ST, "change_key", lambda cfg, watched=(): "same")
    pool = Q.StepPool()
    try:
        Q.tick(cfg, pool=pool)
        Q.tick(cfg, pool=pool)
    finally:
        pool.wait_all()
        pool.shutdown()
    assert "QUEUED" not in {s["state"] for s in S.list_campaigns(cfg, spec_id="SPEC-0001")}
    assert len(journaled(cfg, "ordering_failed")) == 1
