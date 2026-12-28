"""SPEC-0849: an idea without a project is not nw's own work. Isolated config, ideas file and two
temporary git repositories: nw's checkout and the outbound project `acme`."""
import datetime as dt
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from nightwright import identity as ID
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright import spec_numbers as SN
from nightwright import spec_scope as SC
from nightwright import specs as SP
from nightwright.agentic import queue as Q
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import store as S
from nightwright.agentic import suggest as SG
from nightwright.agentic.dashboard import idea_actions as IA
from nightwright.agentic.dashboard import ideas_build

from test_agentic_e2e import (_git, _git_env, make_cfg, make_repo, run_cli,  # noqa: F401
                             script)

pytestmark = pytest.mark.fast

MT = "Meta-Tools"
TEMPLATES = Path(__file__).resolve().parent.parent / "docs" / "specs"


@pytest.fixture
def env(tmp_path):
    repo = make_repo(tmp_path)
    (tmp_path / "other").mkdir()
    acme = make_repo(tmp_path / "other", spec_id="SPEC-0007", spec_rel="docs/specs/0007-theirs.md")
    for name in ("TEMPLATE.md", "TEMPLATE-epic.md"):
        shutil.copy(TEMPLATES / name, repo / "docs" / "specs" / name)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []),
                   outbox={"acme": {"repo_path": str(acme)}})
    del cfg["default_project"]                              # each test sets its own
    return SimpleNamespace(cfg=cfg, repo=repo, acme=acme, tmp=tmp_path)


def capture(env, text="Add a thing", **kw):
    _, _, iid = OW.add_idea(env.cfg, text, **kw)
    return iid


def task(env, iid):
    ORG.invalidate_tasks_cache()
    return Q._idea_task(env.cfg, iid)


def props(env, iid):
    return task(env, iid).properties


def set_prop(env, iid, name, value):
    OW.set_property(env.cfg, task(env, iid), name, value)


def incubate(env, iid):
    """`nw queue unqueued` lists INCUBATE ideas, not bare IDEA ones."""
    OW.set_state(env.cfg, task(env, iid), "INCUBATE")
    return iid


def snapshot(env):
    """Everything a refusal must leave alone."""
    ORG.invalidate_tasks_cache()
    return {
        "specs": sorted(p.name for p in (env.repo / "docs" / "specs").iterdir()),
        "outbox": sorted(str(p) for p in (env.tmp / "outbox").rglob("*.md")),
        "reservations": SN.list_reservations(env.cfg, all_keys=True),
        "campaigns": S.list_campaigns(env.cfg, include_terminal=True),
        "ideas": Path(env.cfg["org_ideas_file"]).read_text(),
    }


def cli(env, monkeypatch, *args):
    ORG.invalidate_tasks_cache()
    return run_cli(env.cfg, monkeypatch, list(args))


def one_line(r):
    return " ".join(r.output.split())


# ---- the rule ------------------------------------------------------------------------------

@pytest.mark.parametrize("given,want", [
    ({}, ""),
    ({"PROJECT": "  "}, ""),
    ({"SPEC": "ACME-0001"}, ""),
    ({"PROJECT": "acme"}, "acme"),
    ({"PROJECT": "acme", "SPEC": "SPEC-0001"}, "acme"),
    ({"SPEC": "SPEC-0001"}, MT),
    ({"CAMPAIGN": "IDEA-1-20261201-aaaa"}, MT),
])
def test_idea_project(given, want):
    t = SimpleNamespace(properties=given)
    assert SC.idea_project(t) == want
    assert SC.is_internal_idea(t) is (want == MT)


# ---- refusals ------------------------------------------------------------------------------

@pytest.mark.parametrize("args,named", [
    (("spec", "new", "--from-idea"), "name it in the command (`--target` / `--internal`), "),
    (("spec", "reserve", "--from-idea"), ""),
    (("queue", "add"), "name it in the command (`--project`), "),
])
def test_refused_without_a_project_and_nothing_changes(env, monkeypatch, args, named):
    iid = capture(env)
    before = snapshot(env)
    extra = ["--yes"] if args[0] == "queue" else []
    r = cli(env, monkeypatch, *args, iid, *extra)
    assert r.exit_code != 0
    assert (f"{iid} has no project. Set one with `nw idea project {iid} --set NAME`, {named}"
            "or set `default_project` in config.yaml.") in one_line(r)
    assert snapshot(env) == before


def test_no_outbound_target_writes_and_reserves_nothing(env, monkeypatch):
    monkeypatch.setattr(SC, "default_project", lambda cfg: "nowhere")
    iid = capture(env)
    before = snapshot(env)
    r = cli(env, monkeypatch, "spec", "new", "--from-idea", iid)
    assert r.exit_code != 0 and "no outbound target" in one_line(r)
    assert snapshot(env) == before


@pytest.mark.parametrize("args", [("spec", "new", "--from-idea"),
                                  ("spec", "reserve", "--from-idea"), ("queue", "add")])
def test_unregistered_default_is_refused_by_name(env, monkeypatch, args):
    env.cfg["default_project"] = "ghost"
    iid = capture(env)
    before = snapshot(env)
    r = cli(env, monkeypatch, *args, iid)
    assert r.exit_code != 0
    assert "`default_project` in config.yaml is 'ghost'" in one_line(r)
    assert snapshot(env) == before


# ---- promote -------------------------------------------------------------------------------

def test_promote_with_an_outbound_default(env, monkeypatch):
    env.cfg["default_project"] = "acme"
    iid = capture(env)
    before = snapshot(env)["specs"]
    r = cli(env, monkeypatch, "spec", "new", "--from-idea", iid)
    assert r.exit_code == 0, r.output
    assert [p.name[:5] for p in (env.tmp / "outbox" / "acme").glob("*.md")] == ["ACME-"]
    assert props(env, iid)["PROJECT"] == "acme"
    assert f"set :PROJECT: acme, from `default_project` in config.yaml" in one_line(r)
    assert "outbound" in one_line(r)
    assert snapshot(env)["specs"] == before


@pytest.mark.parametrize("default,flags,origin", [
    (MT, (), "from `default_project` in config.yaml"),
    ("", ("--internal",), "from `--internal`"),
    ("acme", ("--internal",), "from `--internal`"),
])
def test_promote_internal(env, monkeypatch, default, flags, origin):
    env.cfg["default_project"] = default
    iid = capture(env)
    r = cli(env, monkeypatch, "spec", "new", "--from-idea", iid, *flags)
    assert r.exit_code == 0, r.output
    assert props(env, iid)["SPEC"].startswith("SPEC-")
    assert props(env, iid)["PROJECT"] == MT
    assert f"set :PROJECT: {MT}, {origin}" in one_line(r)


def test_promote_with_target_writes_it(env, monkeypatch):
    iid = capture(env)
    r = cli(env, monkeypatch, "spec", "new", "--from-idea", iid, "--target", "acme")
    assert r.exit_code == 0, r.output
    assert props(env, iid)["PROJECT"] == "acme"
    assert "from `--target`" in one_line(r)


def test_promote_of_an_idea_with_a_project_says_nothing(env, monkeypatch):
    iid = capture(env, project=MT)
    r = cli(env, monkeypatch, "spec", "new", "--from-idea", iid)
    assert r.exit_code == 0, r.output
    assert "had no project" not in r.output


# ---- reserve -------------------------------------------------------------------------------

def test_reserve_with_an_outbound_default(env, monkeypatch):
    env.cfg["default_project"] = "acme"
    iid = capture(env)
    before = snapshot(env)
    r = cli(env, monkeypatch, "spec", "reserve", "--from-idea", iid)
    assert r.exit_code != 0
    for part in ("project acme", "--specs-dir", f"nw idea project {iid}"):
        assert part in one_line(r)
    assert snapshot(env) == before

    specs_dir = env.acme / "docs" / "specs"
    r = cli(env, monkeypatch, "spec", "reserve", "--from-idea", iid, "--specs-dir",
            str(specs_dir))
    assert r.exit_code == 0, r.output
    assert "SPEC-0008" in r.output
    assert f"{iid} had no project: set :PROJECT: acme" in one_line(r)
    assert props(env, iid)["PROJECT"] == "acme"


@pytest.mark.parametrize("where", ["main", "worktree", "not-yet-there"])
def test_reserve_takes_the_project_of_the_specs_dir(env, monkeypatch, where):
    top = env.acme
    if where == "worktree":
        top = env.tmp / "acme-wt"
        _git(env.acme, "worktree", "add", "-q", str(top), "-b", "side")
    specs_dir = top / "docs" / ("new-specs" if where == "not-yet-there" else "specs")
    iid = capture(env)
    r = cli(env, monkeypatch, "spec", "reserve", "--from-idea", iid, "--specs-dir",
            str(specs_dir))
    assert r.exit_code == 0, r.output
    assert props(env, iid)["PROJECT"] == "acme"


def test_reserve_with_a_specs_dir_outside_any_checkout_is_refused(env, monkeypatch):
    iid = capture(env)
    before = snapshot(env)
    r = cli(env, monkeypatch, "spec", "reserve", "--from-idea", iid, "--specs-dir",
            str(env.tmp / "loose"))
    assert r.exit_code != 0 and f"{iid} has no project" in one_line(r)
    assert snapshot(env) == before


def test_reserve_in_nws_own_repository_means_meta_tools(env, monkeypatch):
    env.cfg["default_project"] = "acme"
    iid = capture(env)
    r = cli(env, monkeypatch, "spec", "reserve", "--from-idea", iid, "--specs-dir",
            str(env.repo / "docs" / "specs"))
    assert r.exit_code == 0, r.output
    assert props(env, iid)["PROJECT"] == MT


def test_reserve_of_an_idea_with_another_project_needs_no_specs_dir(env, monkeypatch):
    iid = capture(env, project="acme")
    r = cli(env, monkeypatch, "spec", "reserve", "--from-idea", iid)
    assert r.exit_code == 0, r.output


# ---- queue add -----------------------------------------------------------------------------

@pytest.mark.parametrize("default,flags,want", [
    ("", ("--project", "acme"), "acme"),
    ("acme", (), "acme"),
    (MT, (), MT),
])
def test_queue_add_writes_the_project(env, monkeypatch, default, flags, want):
    env.cfg["default_project"] = default
    iid = capture(env)
    before = snapshot(env)
    r = cli(env, monkeypatch, "queue", "add", iid, "--json", *flags)
    assert r.exit_code == 0, r.output
    plan = json.loads(r.output)
    assert plan["project"] == want
    assert plan.get("project_from") == ("default_project" if default else None)
    assert snapshot(env) == before                                     # dry run

    r = cli(env, monkeypatch, "queue", "add", iid, "--json", "--yes", *flags)
    assert r.exit_code == 0, r.output
    assert S.read_state(env.cfg, json.loads(r.output)["campaign"])["project"] == want
    assert props(env, iid)["PROJECT"] == want
    assert props(env, iid)["CAMPAIGN"] == json.loads(r.output)["campaign"]


def test_queue_add_plan_and_dashboard_say_the_default(env, monkeypatch):
    env.cfg["default_project"] = "acme"
    iid = capture(env)
    r = cli(env, monkeypatch, "queue", "add", iid)
    assert r.exit_code == 0 and "default_project" in r.output
    p = Q.plan_add_idea(env.cfg, iid)
    effects = IA._effects(env.cfg, p, "s", {"free": 1})
    assert "Project acme, from `default_project` in config.yaml." in effects
    named = Q.plan_add_idea(env.cfg, iid, project="acme")
    assert "Project acme." in IA._effects(env.cfg, named, "s", {"free": 1})


def test_dashboard_add_refuses_like_other_refusals(env):
    iid = capture(env)
    with pytest.raises(IA.ANS.Refusal) as e:
        IA._check(env.cfg, iid)
    assert e.value.status == 409 and "has no project" in json.dumps(e.value.body)


# ---- the pages -----------------------------------------------------------------------------

def pages(env):
    ORG.invalidate_tasks_cache()
    board = {r["id"]: r["project"] for r in ideas_build.build(env.cfg)["list"]["ideas"]}
    doc = RV.build(env.cfg)
    return board, doc


def test_pages_show_no_project(env):
    iid = incubate(env, capture(env))
    board, doc = pages(env)
    assert board[iid] == "(no project)"
    entry = next(i for i in doc["ideas"] if i["id"] == iid)
    assert entry["project"] == ID.UNKNOWN and "action" not in entry
    counts = {p["name"]: p["ideas"] for p in doc["projects"]}
    assert counts[ID.UNKNOWN] == 1 and not counts.get(MT)
    assert doc["summary"]["ideas"] == 1             # SPEC-0861: one with no project counts

    row = next(r for r in Q.unqueued_view(env.cfg)["items"] if r["id"] == iid)
    assert row["project"] == ""
    assert [x["code"] for x in row["reasons"]] == ["no-spec", "no-project"]
    assert row["next"] == f"nw idea project {iid} --set NAME"


@pytest.mark.parametrize("default,offered", [("", False), ("acme", True), ("ghost", False)])
def test_roadmap_add_action_follows_the_queue_project(env, default, offered):
    env.cfg["default_project"] = default
    iid = capture(env)
    entry = next(i for i in pages(env)[1]["ideas"] if i["id"] == iid)
    assert ("action" in entry) is offered
    assert entry["project"] == ID.UNKNOWN                  # the default never displays


@pytest.mark.parametrize("default,flagged", [("", True), ("acme", False), ("ghost", True)])
def test_unqueued_reason_needs_a_usable_default(env, default, flagged):
    env.cfg["default_project"] = default
    iid = incubate(env, capture(env))
    row = next(r for r in Q.unqueued_view(env.cfg)["items"] if r["id"] == iid)
    assert row["project"] == ""
    assert ("no-project" in [x["code"] for x in row["reasons"]]) is flagged
    assert (row["next"] == f"nw queue add {iid}") is not flagged


@pytest.mark.parametrize("default", ["", MT])
def test_suggest_leaves_a_project_less_idea_out(env, default):
    env.cfg["default_project"] = default
    bare, named = (incubate(env, capture(env, "bare one")),
                   incubate(env, capture(env, "named one", project=MT)))
    settings = {**SG.settings_for(env.cfg)[0], "projects": {MT: "on"}}
    ORG.invalidate_tasks_cache()
    found = json.dumps(SG.candidates(env.cfg, settings, dt.datetime.now().astimezone()),
                       default=str)
    assert named in found and bare not in found
    assert {bare, named} <= {r["id"] for r in Q.unqueued_view(env.cfg)["items"]}


@pytest.mark.parametrize("prop,value", [("CAMPAIGN", "IDEA-1-20261201-aaaa"),
                                        ("SPEC", "SPEC-0001")])
def test_work_already_made_reads_as_meta_tools(env, prop, value):
    iid = capture(env)
    set_prop(env, iid, prop, value)
    before = Path(env.cfg["org_ideas_file"]).read_text()
    board, doc = pages(env)
    assert board[iid] == MT
    if prop == "CAMPAIGN":
        assert next(i for i in doc["ideas"] if i["id"] == iid)["project"] == MT
    assert Path(env.cfg["org_ideas_file"]).read_text() == before


def test_epic_of_a_project_less_idea_resolves(env):
    (env.repo / "docs" / "specs" / "0002-epic.md").write_text(
        "---\nid: SPEC-0002\ntitle: e\nkind: epic\nstatus: accepted\ncreated: 2026-12-01\n---\n")
    iid = capture(env, epic="SPEC-0002")
    assert SP._idea_parent(env.cfg, task(env, iid), MT) == "SPEC-0002"
    record = ID.LinksIndex(env.cfg).get()._idea_record(task(env, iid))
    assert (record["project"], record["epic"], record["epic_project"]) == (
        ID.UNKNOWN, "SPEC-0002", MT)


@pytest.mark.parametrize("props_,want", [({}, ID.UNKNOWN),
                                         ({"CAMPAIGN": "IDEA-1-20261201-aaaa"}, MT)])
def test_a_wait_on_an_idea_shows_its_project(env, props_, want):
    first, waiter = capture(env, "first"), capture(env, "second")
    for name, value in props_.items():
        set_prop(env, first, name, value)
    set_prop(env, waiter, "AFTER", first)
    record = ID.LinksIndex(env.cfg).get()._idea_record(task(env, waiter))
    assert [w["project"] for w in record["waits"]] == [want]


def test_spec_link_of_a_project_less_idea_still_works(env):
    (env.repo / "docs" / "specs" / "0003-later.md").write_text(
        "---\nid: SPEC-0003\ntitle: later\nstatus: accepted\ncreated: 2099-01-01\n---\n")
    iid = capture(env)
    assert SP.plan_spec_link(env.cfg, iid, "SPEC-0003")["action"] == "link"


# ---- check-numbers -------------------------------------------------------------------------

def collide(repo, number, a, b):
    """`number` under two filenames: `a` on main's checkout, `b` on a branch."""
    _git(repo, "checkout", "-q", "-b", "other")
    (repo / "docs" / "specs" / f"{number}-{b}.md").write_text("b\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "b")
    _git(repo, "checkout", "-q", "main")
    (repo / "docs" / "specs" / f"{number}-{a}.md").write_text("a\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "a")


@pytest.mark.parametrize("where", ["main", "worktree"])
def test_check_numbers_checks_the_project_it_runs_in(env, monkeypatch, where):
    collide(env.acme, "0009", "mine", "yours")
    top = env.acme
    if where == "worktree":
        top = env.tmp / "acme-wt"
        _git(env.acme, "worktree", "add", "-q", str(top), "-b", "side")
    monkeypatch.chdir(top)
    specs_dir = os.path.realpath(top / "docs" / "specs")
    r = cli(env, monkeypatch, "spec", "check-numbers")
    assert r.exit_code == 1, r.output
    assert "SPEC-0009" in r.output and f"checked {specs_dir}" in r.output
    assert f"nw spec reserve --specs-dir {specs_dir}" in r.output
    r = cli(env, monkeypatch, "spec", "check-numbers", "--json")
    assert json.loads(r.output)["specs_dir"] == specs_dir

    monkeypatch.chdir(env.repo)                             # nw's own checkout: as before
    r = cli(env, monkeypatch, "spec", "check-numbers")
    assert r.exit_code == 0, r.output
    assert r.output.strip() == "no spec-number collisions"
    assert "specs_dir" not in json.loads(cli(env, monkeypatch, "spec", "check-numbers",
                                             "--json").output)


def test_check_numbers_in_a_project_without_a_specs_directory(env, monkeypatch):
    shutil.rmtree(env.acme / "docs")
    monkeypatch.chdir(env.acme)
    specs_dir = os.path.realpath(env.acme) + "/docs/specs"
    r = cli(env, monkeypatch, "spec", "check-numbers")
    assert r.exit_code == 0, r.output
    assert "no spec-number collisions" in r.output and specs_dir in r.output


# ---- automatic adds ------------------------------------------------------------------------

def test_repeats_queueing_with_no_project_means_meta_tools(env, monkeypatch):
    from nightwright.agentic import repeats
    env.cfg["default_project"] = "acme"
    iid = capture(env)
    doc = {"markers": {"m": {"idea_id": iid, "project": None, "campaign": None}}, "filed": []}
    monkeypatch.setattr(repeats, "_save", lambda cfg, doc: None)
    ORG.invalidate_tasks_cache()
    repeats._queue_pending(env.cfg, doc)
    assert S.read_state(env.cfg, doc["markers"]["m"]["campaign"])["project"] == MT
    assert props(env, iid)["PROJECT"] == MT


@pytest.mark.parametrize("given,want", [({}, MT), ({"project": "acme"}, "acme")])
def test_post_merge_ideas_of_a_campaign_keep_its_project(env, monkeypatch, given, want):
    """An old campaign state with no `project` means `Meta-Tools`."""
    from nightwright.agentic import auto_decisions as AD
    monkeypatch.setattr(AD, "_save", lambda *a: None)
    env.cfg["default_project"] = "acme"                    # never what decides it
    state = {"id": "c1", "spec_id": "SPEC-0001", **given,
             "deferrals": [{"key": "AC1", "text": "t", "how_to_check": "h"}]}
    events = []
    ORG.invalidate_tasks_cache()
    AD.capture_followups(env.cfg, state, events)
    assert events == []
    check = state["deferrals"][0]["idea_id"]
    assert props(env, check)["PROJECT"] == want

    bug = AD._file_check_bug(env.cfg, state, {
        "key": "AC1", "idea_id": check, "text": "t",
        "failed": {"date": "2026-12-28", "evidence": "e"}})
    assert bug != check and props(env, bug)["PROJECT"] == want


def test_seeding_one_of_nws_own_epics_gives_meta_tools(env):
    (env.repo / "docs" / "specs" / "0002-epic.md").write_text(
        "---\nid: SPEC-0002\ntitle: e\nkind: epic\nstatus: accepted\ncreated: 2026-12-01\n---\n\n"
        "## Breakdown / sub-specs\n\n- [ ] plain child\n- [ ] their child (project: acme)\n")
    env.cfg["default_project"] = "acme"
    ORG.invalidate_tasks_cache()
    plain, theirs = SP.seed_ideas_from_epic(env.cfg, "SPEC-0002")
    assert props(env, plain)["PROJECT"] == MT
    assert props(env, theirs)["PROJECT"] == "acme"
