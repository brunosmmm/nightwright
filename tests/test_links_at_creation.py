"""SPEC-0730: unknown and conflicting epics are refused where SPEC-0726 checks links, a Breakdown line
counts as an epic link, and `nw spec new` / `reserve` run the same check. The missing-link rule and the
`nw queue add` flags themselves are tested in `test_queue_add_links.py`."""
import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright import identity as ID
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright import spec_links
from nightwright import spec_numbers as SN
from nightwright import specs as SP
from nightwright.agentic import auto_decisions as AD
from nightwright.agentic import followups as FU
from nightwright.agentic import queue as Q
from nightwright.agentic import remainders as RM
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import spec_write as SW
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import idea_actions as IA
from nightwright.agentic.dashboard import roadmap_actions as RA
from nightwright.specmeta import split_frontmatter
from test_agentic_e2e import make_cfg, make_repo, run_cli, script

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
SINCE = "2026-06-01"                     # the rule's day in these tests
NEW, OLD = SINCE, "2026-05-31"           # the boundary day is new
TEMPLATE = ("---\nid: SPEC-NNNN\ntitle: x\nstatus: draft\nowner: user\ncreated: YYYY-MM-DD\n"
            "{kind}source_idea:\nparent:\n---\n## Context\n")


def write_spec(directory, sid, *, created=NEW, body="", **fm):
    meta = {"id": sid, "title": sid, "status": "accepted", "owner": "user", "created": created,
            **fm}
    path = directory / f"{sid.split('-')[1]}-s.md"
    path.write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items() if v is not None)
                    + "---\n" + body)
    return path


def write_epic(directory, sid, *ideas):
    body = "## Breakdown / sub-specs\n\n" + "".join(f"- [ ] existing {i}\n" for i in ideas)
    return write_spec(directory, sid, kind="epic", body=body, source_idea="none")


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A checkout with two epics, and a second registered project with its own SPEC numbers."""
    monkeypatch.setattr(spec_links, "LINKS_REQUIRED_FROM", SINCE)
    repo = make_repo(tmp_path)
    (tmp_path / "other").mkdir()
    board = make_repo(tmp_path / "other")
    config = board / ".nw" / "project.yaml"
    config.write_text(config.read_text().replace("project: Meta-Tools\n", ""))
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []),
                   outbox={"boardwright": {"repo_path": str(board)}})
    specs = repo / "docs" / "specs"
    for epic in ("SPEC-0010", "SPEC-0011"):
        write_epic(specs, epic)
    (specs / "TEMPLATE.md").write_text(TEMPLATE.format(kind=""))
    (specs / "TEMPLATE-epic.md").write_text(TEMPLATE.format(kind="kind: epic\n"))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    return cfg, specs, board / "docs" / "specs"


def idea(cfg, created=NEW, **props):
    _, _, iid = OW.add_idea(cfg, "A thing")
    ORG.invalidate_tasks_cache()
    task = Q._idea_task(cfg, iid)
    OW.set_property(cfg, task, "CREATED", f"[{created} Mon 10:00]")
    for key, value in props.items():
        ORG.invalidate_tasks_cache()
        OW.set_property(cfg, Q._idea_task(cfg, iid), key.upper(), value)
    ORG.invalidate_tasks_cache()
    return iid


def prop(cfg, iid, name="EPIC"):
    ORG.invalidate_tasks_cache()
    return Q._idea_task(cfg, iid).properties.get(name)


@pytest.fixture
def index_count(monkeypatch):
    made = []
    init = ID.Index.__init__
    monkeypatch.setattr(ID.Index, "__init__",
                        lambda self, cfg, **kw: (made.append(1), init(self, cfg, **kw))[1])
    return made


def idea_case(cfg, specs, case, created):
    """An idea with the named link fault."""
    iid = idea(cfg, created, **{"none_listed": {"epic": "none"}, "listed_twice": {}}.get(
        case, {"epic": "SPEC-9999" if case == "unknown" else "SPEC-0010"}))
    if case != "unknown":
        write_epic(specs, "SPEC-0011", iid)
    if case == "listed_twice":
        write_epic(specs, "SPEC-0010", iid)
    return iid


IDEA_CASES = [("conflicting", r"conflicting epics (breakdown SPEC-0011, :EPIC: SPEC-0010)"),
              ("none_listed", r"conflicting epics (breakdown SPEC-0011, :EPIC: none)"),
              ("listed_twice", r"conflicting epics (breakdown SPEC-0010, breakdown SPEC-0011)"),
              ("unknown", r"an unknown epic (:EPIC: SPEC-9999)")]


@pytest.mark.parametrize("case,fault", IDEA_CASES)
def test_queue_add_idea_new_is_refused_and_old_warns(env, monkeypatch, case, fault):
    cfg, specs, _ = env
    new = idea_case(cfg, specs, case, NEW)
    with pytest.raises(ValueError) as e:
        Q.plan_add_idea(cfg, new)
    assert f"{new} has {fault}: correct its `:EPIC:`" in str(e.value)
    old = idea_case(cfg, specs, case, OLD)
    [warning] = Q.plan_add_idea(cfg, old)["link_warnings"]
    assert f"{old} has {fault}; queued because" in warning
    r = run_cli(cfg, monkeypatch, ["queue", "add", old, "--yes"])
    assert r.exit_code == 0 and fault in " ".join(r.output.split()), r.output
    assert [c["idea"]["id"] for c in S.list_campaigns(cfg)] == [old]


def test_set_epic_against_a_breakdown_is_refused(env):
    cfg, specs, _ = env
    iid = idea(cfg)
    write_epic(specs, "SPEC-0011", iid)
    for epic in ("SPEC-0010", "none"):
        with pytest.raises(ValueError, match="conflicting epics"):
            Q.plan_add_idea(cfg, iid, set_epic=epic)
    assert Q.plan_add_idea(cfg, iid, set_epic="SPEC-0011")["set_epic"] == "SPEC-0011"


SPEC_CASES = [
    ("conflicting epics (parent SPEC-0011, :EPIC: SPEC-0010)",
     {"source_idea": "@", "parent": "SPEC-0011"}),
    ("conflicting epics (parent none, :EPIC: SPEC-0010)", {"source_idea": "@", "parent": "none"}),
    ("an unknown epic (parent SPEC-9999)", {"source_idea": "none", "parent": "SPEC-9999"})]


@pytest.mark.parametrize("fault,fm", SPEC_CASES)
def test_queue_add_spec_new_is_refused_and_old_warns(env, fault, fm):
    cfg, specs, _ = env
    iid = idea(cfg, OLD, epic="SPEC-0010")
    fm = {k: iid if v == "@" else v for k, v in fm.items()}
    write_spec(specs, "SPEC-0002", **fm)
    with pytest.raises(ValueError) as e:
        Q.plan_add(cfg, "SPEC-0002", force=True)
    assert f"SPEC-0002 has {fault}: name one epic" in str(e.value)
    write_spec(specs, "SPEC-0002", created=OLD, **fm)
    [warning] = Q.plan_add(cfg, "SPEC-0002", force=True)["link_warnings"]
    assert f"SPEC-0002 has {fault}; queued because" in warning


def test_a_decided_none_is_no_problem(env):
    cfg, specs, _ = env
    write_spec(specs, "SPEC-0002", source_idea="none", parent="none")
    assert "link_warnings" not in Q.plan_add(cfg, "SPEC-0002", force=True)
    assert "link_warnings" not in Q.plan_add_idea(cfg, idea(cfg, epic="none"))


def test_split_child_only_warns_of_a_conflict(env, monkeypatch):
    """Its links are copied from the original; a missing key is still SPEC-0726's refusal."""
    cfg, specs, _ = env
    monkeypatch.setattr(Q, "_split_origin", lambda *a, **k: {"id": "c-split"})
    write_spec(specs, "SPEC-0002", source_idea=idea(cfg, epic="SPEC-0010"), parent="SPEC-0011")
    plan = Q.plan_add(cfg, "SPEC-0002")
    assert plan["review"] == "split_child" and "conflicting epics" in plan["link_warnings"][0]
    write_spec(specs, "SPEC-0002")
    with pytest.raises(ValueError, match="is missing"):
        Q.plan_add(cfg, "SPEC-0002")


def test_two_projects_with_the_same_number(env):
    cfg, specs, board = env
    write_spec(specs, "SPEC-0002", source_idea="none", parent="none")
    write_spec(board, "SPEC-0002", source_idea="none", parent="SPEC-0010")
    assert "link_warnings" not in Q.plan_add(cfg, "SPEC-0002", force=True)
    with pytest.raises(ValueError, match="unknown epic"):           # 0010 is not boardwright's
        Q.plan_add(cfg, "SPEC-0002", project="boardwright", force=True)


def test_a_batch_builds_one_index(env, monkeypatch, index_count):
    cfg, specs, _ = env
    write_spec(specs, "SPEC-0002", source_idea="none", parent="none")
    ids = [idea(cfg), idea(cfg), "SPEC-0002"]
    r = run_cli(cfg, monkeypatch, ["queue", "add", *ids, "--no-epic", "--skip-invalid", "--yes"])
    assert [prop(cfg, i) for i in ids[:2]] == ["none", "none"], r.output
    assert len(S.list_campaigns(cfg)) == 2 and len(index_count) == 1


def test_roadmap_builds_one_index(env, index_count, monkeypatch):
    cfg, specs, _ = env
    for sid in ("SPEC-0002", "SPEC-0003"):
        write_spec(specs, sid, source_idea="none", parent="none")
    monkeypatch.setattr(Q.SR, "check_admissible", lambda *a: {"admission": "approve"})
    rows = [{"id": sid, "project": "Meta-Tools", "note": None, "state": None, "kind": "feature", "parts": None,
             "ticked_not_closed": False, "spec_status": "accepted", "needs": [], "cycle": [],
             "campaign": None} for sid in ("SPEC-0002", "SPEC-0003")]
    RV._actions(cfg, rows)
    assert [r["action"] for r in rows] == [{"kind": "add"}] * 2 and len(index_count) == 1


def test_dashboard_previews_refuse_new_and_warn_old(env, monkeypatch):
    cfg, specs, _ = env
    monkeypatch.setattr(Q.SR, "check_admissible", lambda *a: {"admission": "approve"})
    with pytest.raises(Exception) as e:
        IA._check(cfg, idea(cfg, epic="SPEC-9999"))
    assert "unknown epic" in str(e.value.body)
    assert any("has no epic link" in x
               for x in IA._effects(cfg, IA._check(cfg, idea(cfg, OLD)), "s",
                                     Q.slot_counts(cfg)))
    write_spec(specs, "SPEC-0002", source_idea="none", parent="SPEC-9999")
    with pytest.raises(Exception) as e:
        RA._check(cfg, "SPEC-0002", "add")
    assert "unknown epic" in str(e.value.body)
    write_spec(specs, "SPEC-0002", created=OLD, source_idea="none", parent="SPEC-9999")
    row, p = RA._check(cfg, "SPEC-0002", "add")
    assert any("unknown epic" in x for x in RA._plan(cfg, row, "add", p)[2])


def test_spec_new(env, monkeypatch):
    cfg, specs, _ = env
    iid = idea(cfg)
    before = sorted(specs.iterdir())
    r = run_cli(cfg, monkeypatch, ["spec", "new", "--from-idea", iid])
    assert r.exit_code != 0 and "pass --set-epic SPEC-NNNN or --no-epic" in r.output, r.output
    assert sorted(specs.iterdir()) == before and SN.list_reservations(cfg) == []
    for extra in (["--set-epic", "SPEC-0010", "--epic"], ["--no-epic", "--epic"]):
        assert run_cli(cfg, monkeypatch, ["spec", "new", "--from-idea", iid, *extra]).exit_code == 2
    assert run_cli(cfg, monkeypatch, ["spec", "new", "--no-epic"]).exit_code == 2
    r = run_cli(cfg, monkeypatch, ["spec", "new", "--from-idea", iid, "--set-epic", "SPEC-9999"])
    assert r.exit_code == 1 and "not a spec of `kind: epic`" in r.output
    assert sorted(specs.iterdir()) == before and prop(cfg, iid) is None
    r = run_cli(cfg, monkeypatch, ["spec", "new", "--from-idea", iid, "--set-epic", "SPEC-0010"])
    assert r.exit_code == 0, r.output
    assert prop(cfg, iid) == "SPEC-0010"
    made = next(p for p in specs.iterdir() if p not in before)
    assert split_frontmatter(made.read_text())[0]["parent"] == "SPEC-0010"
    old = idea(cfg, OLD)
    r = run_cli(cfg, monkeypatch, ["spec", "new", "--from-idea", old])
    assert r.exit_code == 0 and "has no epic link; allowed because" in r.output, r.output


def test_spec_new_does_not_change_a_recorded_epic(env, monkeypatch):
    cfg, _, _ = env
    iid = idea(cfg, epic="SPEC-0010")
    for command in ("new", "reserve"):
        r = run_cli(cfg, monkeypatch, ["spec", command, "--from-idea", iid, "--no-epic"])
        assert r.exit_code == 1 and f"nw idea epic {iid} --set none" in r.output, r.output
    assert prop(cfg, iid) == "SPEC-0010" and SN.list_reservations(cfg) == []


def test_spec_reserve(env, monkeypatch):
    cfg, _, _ = env
    iid = idea(cfg)
    r = run_cli(cfg, monkeypatch, ["spec", "reserve", "--from-idea", iid])
    assert r.exit_code != 0 and SN.list_reservations(cfg) == [], r.output
    assert run_cli(cfg, monkeypatch, ["spec", "reserve", "--no-epic"]).exit_code == 2
    r = run_cli(cfg, monkeypatch, ["spec", "reserve", "--from-idea", iid, "--no-epic"])
    assert r.exit_code == 0, r.output
    assert r.stdout.strip().startswith("SPEC-") and len(r.stdout.split()) == 1
    assert f"source_idea: {iid}" in r.stderr and "parent: none" in r.stderr
    assert prop(cfg, iid) == "none"
    r = run_cli(cfg, monkeypatch, ["spec", "reserve", "--from-idea", iid, "--json"])
    assert json.loads(r.stdout)["links"] == {"source_idea": iid, "parent": "none"}


def test_breakdown_only_idea_gets_the_epic(env, monkeypatch):
    cfg, specs, _ = env
    iid = idea(cfg)
    write_epic(specs, "SPEC-0011", iid)
    r = run_cli(cfg, monkeypatch, ["queue", "add", iid, "--yes"])
    assert r.exit_code == 0, r.output
    assert S.list_campaigns(cfg)[0]["idea"]["epic"] == "SPEC-0011"
    st = S.list_campaigns(cfg)[0]
    Q._reset_spec_write(cfg, st)                        # a resume takes a fresh snapshot
    assert st["idea"]["epic"] == "SPEC-0011"
    path, _sid = SP.scaffold_from_idea(cfg, iid, force=True)
    assert split_frontmatter(path.read_text())[0]["parent"] == "SPEC-0011"
    path, _sid = SP.scaffold_outbound(cfg, "boardwright", from_idea=iid, force=True)
    assert split_frontmatter(path.read_text())[0]["parent"] == "SPEC-0011"


def test_a_breakdown_of_another_project_is_not_the_parent(env):
    """A bare `SPEC-NNNN` means the spec's own project's, so the id cannot be written there."""
    cfg, specs, _ = env
    iid = idea(cfg, project="boardwright")
    write_epic(specs, "SPEC-0011", iid)
    index = ID.Index(cfg)
    task = Q._idea_task(cfg, iid)
    assert "link_warnings" not in Q.plan_add_idea(cfg, iid)
    assert ID.breakdown_epic(index, task, "boardwright") is None
    assert ID.breakdown_epic(index, task, "Meta-Tools") == "SPEC-0011"


def test_a_breakdown_is_found_with_and_without_the_full_link_pass(env):
    cfg, specs, _ = env
    iid, other = idea(cfg), idea(cfg)
    write_epic(specs, "SPEC-0011", iid.lower())
    (specs / "0010-s.md").write_text((specs / "0010-s.md").read_text() + f"\n## Notes\n\n{iid}\n")
    for full in (True, False):
        index = ID.Index(cfg, breakdowns=full)
        assert [[e.id for e in index._breakdowns_of(index.ideas[i][0])]
                for i in (iid, other)] == [["SPEC-0011"], []]


def _spec_lint():
    spec = importlib.util.spec_from_file_location("spec_lint_730", ROOT / "tools/spec_lint.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("kind", ["epic_against_breakdown", "two_breakdowns"])
def test_old_conflicting_idea_queues_and_its_spec_passes(env, monkeypatch, kind):
    cfg, specs, _ = env
    iid = idea(cfg, OLD, **({"epic": "SPEC-0010"} if kind == "epic_against_breakdown" else {}))
    write_epic(specs, "SPEC-0011", iid)
    if kind == "two_breakdowns":
        write_epic(specs, "SPEC-0010", iid)
    r = run_cli(cfg, monkeypatch, ["queue", "add", iid, "--yes"])
    assert r.exit_code == 0 and "conflicting epics" in r.output, r.output
    snapshot = S.list_campaigns(cfg)[0]["idea"]
    parent = "SPEC-0010" if kind == "epic_against_breakdown" else "none"
    fm = {"id": "SPEC-0002", "title": "t", "status": "accepted", "owner": "user",
          "created": dt.date(2026, 12, 1), "source_idea": iid, "parent": parent}
    assert not [p for p in SW._front_matter_problems(fm, "SPEC-0002", snapshot) if "parent" in p]
    lint = _spec_lint()
    epic = {"id": "SPEC-0010", "kind": "epic", "status": "accepted", "title": "e", "owner": "u",
            "created": dt.date(2026, 1, 1), "source_idea": "none"}
    body = "## Test plan\n\nrun it\n"
    rows = [{"path": specs / f"{num}-s.md", "file": f"{num}-s.md", "num": num, "id": meta["id"],
             "fm": meta, "raw_fm_ok": True, "body": body, "text": body,
             "sections": lint.sections(body), "kind": meta.get("kind", "feature"),
             "status": meta["status"]} for num, meta in (("0002", fm), ("0010", epic))]
    result = lint.validate(rows)
    assert "parent" not in str(result), result


def test_filed_ideas_carry_an_epic(env, monkeypatch):
    cfg, specs, _ = env
    write_spec(specs, "SPEC-0002", source_idea="none", parent="SPEC-0010")
    under = {"id": "c1", "project": "Meta-Tools", "spec_id": "SPEC-0002",
             "spec": {"rel_path": "docs/specs/0002-s.md", "id": "SPEC-0002"},
             "repo": {"root": str(specs.parents[1])}}
    part = {"key": "k", "title": "Rest", "scope": "the rest", "project": "Meta-Tools"}
    rest = RM._file_one(cfg, under, {"parent": "none"}, part, "")
    assert prop(cfg, rest) == "none"
    monkeypatch.setattr(spec_links, "LINKS_REQUIRED_FROM", "2000-01-01")    # a new item
    assert "link_warnings" not in Q.plan_add_idea(cfg, rest)
    under["deferrals"] = [{"key": "AC1", "text": "t", "how_to_check": "h"}]
    monkeypatch.setattr(AD, "_save", lambda *a: None)
    AD.capture_followups(cfg, under, [])
    assert prop(cfg, under["deferrals"][0]["idea_id"]) == "SPEC-0010"
    group = {"spec_id": "SPEC-0002", "group_id": None, "lines": ["- [ ] x"], "_text": "",
             "singles": [], "_fold": {},
             "_first": type("T", (), {"project": "Meta-Tools", "epic": None})()}
    FU._apply_group(cfg, group)
    assert prop(cfg, group["group_id"]) == "none"


def test_skills_name_the_epic_flags():
    for name in ("new-work", "orient", "seed", "explore", "rework", "conduct", "steward",
                 "export"):
        text = (ROOT / "skills" / f"nw-{name}" / "SKILL.md").read_text()
        if any(c in text for c in ("nw queue add", "nw spec new", "nw spec reserve")):
            assert "--no-epic" in text, name
