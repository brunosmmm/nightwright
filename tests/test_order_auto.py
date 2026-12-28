"""SPEC-0809: the automatic mode of the queue order. Two temporary queues: `world`, specs queued in
a real repo with the facts gathered for real; `bare`, hand-written campaign states with the facts
and suggestions stated by the test."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nightwright.agentic import decisions as D
from nightwright.agentic import order_hand as OH
from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_facts as F
from nightwright.agentic import ordering_store as ST
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.cli import cli
from nightwright.completion import complete_order_change_id

from test_agentic_e2e import SPEC_ACCEPTED, _git, _write, make_cfg, make_repo, script, write_review
from test_order_drop_wait import camp, facts, part, removals
from test_order_suggestions_integration import campaign, cid, name_in, nw, set_slots, set_state

pytestmark = pytest.mark.fast

MT = "Meta-Tools"
FIXTURE = Path(__file__).parent / "fixtures" / "order_20261225.json"


def tick(cfg):
    pool = SimpleNamespace(ordering_failed=None, runner_since=None)
    ST.on_tick(cfg, pool)
    assert pool.ordering_failed is None
    return pool


def set_mode(cfg, mode="auto"):
    cfg["agentic"]["ordering"] = {"mode": mode}


def changes(cfg):
    return ST.load(cfg).get("changes") or []


def decided(cfg, rule="ordering.apply"):
    return [r for r in D.read(cfg) if r["rule"] == rule]


def states(cfg):
    return {s["id"]: (s.get("after"), s.get("after_removed"), s.get("priority"),
                      s.get("priority_set"), s.get("place")) for s in S.list_campaigns(cfg)}


def refs(state):
    return [e["ref"] for e in Q.after_entries(state)]


# ---- the real queue ---------------------------------------------------------------------------

@pytest.fixture
def world(tmp_path, monkeypatch):
    """SPEC-0001 and SPEC-0002 queued. `files` and `needs` replace the order scout's estimates."""
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    path = _write(repo, "docs/specs/0002-second.md",
                  SPEC_ACCEPTED.format(id="SPEC-0002", extra=""))
    write_review(cfg, path, "SPEC-0002")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "second spec")
    for spec in ("SPEC-0001", "SPEC-0002"):
        nw("add", spec, "--yes")
    w = SimpleNamespace(cfg=cfg, repo=repo, files={}, needs="no")
    real = F.gather

    def gather(cfg, *, progress=None):
        got, schedule = real(cfg, progress=progress)
        for entry in got["campaigns"].values():
            if files := w.files.get(entry["spec_id"]):
                entry["scout_files"] = files
        got["needs"] = {a: {b: w.needs for b in got["campaigns"] if b != a}
                        for a in got["campaigns"]}
        return got, schedule

    monkeypatch.setattr(F, "gather", gather)
    return w


def share(world, path="pyproject.toml"):
    for spec_file in ("0001-trivial.md", "0002-second.md"):
        name_in(world.repo, spec_file, f"\nTouches `{path}`.\n")


def wait_to_drop(world):
    """An unneeded wait of SPEC-0002, set by an agent."""
    world.files = {"SPEC-0001": ["src/a.py"], "SPEC-0002": ["src/b.py"]}
    nw("after", cid(world.cfg, "SPEC-0002"), "--add", "SPEC-0001", "--by", "conductor", "--yes",
       "--why", "test")


def priority_to_raise(world):
    """A person gave SPEC-0002, which waits for SPEC-0001, priority 1."""
    nw("after", cid(world.cfg, "SPEC-0002"), "--add", "SPEC-0001", "--yes")
    nw("prioritize", cid(world.cfg, "SPEC-0002"), "1", "--yes")
    world.needs = "yes"                             # no removal of that wait


SETUPS = {"add_wait": share, "drop_wait": wait_to_drop, "prioritize": priority_to_raise}


def applied(world, kind):
    """`kind` set up and applied by one tick: its change record."""
    SETUPS[kind](world)
    set_mode(world.cfg)
    tick(world.cfg)
    (change,) = changes(world.cfg)
    assert (change["edit"], change["status"]) == (kind, "made")
    return change


def target_spec(kind):
    return "SPEC-0001" if kind == "prioritize" else "SPEC-0002"


@pytest.mark.parametrize("agentic", [{}, {"ordering": {"mode": "suggest"}},
                                     {"ordering": {"mode": "off"}},
                                     {"project_ordering": {"Other": {"mode": "auto"}}}])
def test_without_auto_a_tick_edits_nothing(world, agentic):
    share(world)
    _write(world.repo, ".nw/project.yaml",                  # a project file turns nothing on
           "ordering: {mode: auto}\nagentic: {ordering: {mode: auto}}\n")
    world.cfg["agentic"].pop("ordering", None)
    world.cfg["agentic"].update(agentic)
    before = states(world.cfg)
    tick(world.cfg)
    assert states(world.cfg) == before and changes(world.cfg) == [] and decided(world.cfg) == []


def test_auto_for_one_project_alone_turns_it_on(world):
    share(world)
    set_mode(world.cfg, "off")
    world.cfg["agentic"]["project_ordering"] = {MT: {"mode": "auto"}}
    tick(world.cfg)
    assert [c["edit"] for c in changes(world.cfg)] == ["add_wait"]


@pytest.mark.parametrize("kind", SETUPS)
def test_each_edit_is_applied_recorded_and_decided(world, kind):
    change = applied(world, kind)
    st = campaign(world.cfg, target_spec(kind))
    assert change["campaign"] == st["id"] and change["project"] == MT and change["basis"]
    if kind == "add_wait":
        (entry,) = Q.after_entries(st)
        assert entry["by"] == "ordering" and not entry["for_human"]
        assert change["other"] == entry["ref"] and change["added"] == [entry["ref"]]
    elif kind == "drop_wait":
        assert refs(st) == [] and st["after_removed"][0]["by"] == "ordering"
        assert change["other"] == "SPEC-0001" and change["added"] == []
    else:
        assert st["priority"] == 1 and st["priority_set"]["by"] == "ordering"
        assert (change["from"], change["to"], change["other"]) == (3, 1, None)
    (record,) = decided(world.cfg)
    assert (record["kind"], record["by"], record["campaign"], record["rationale"]) == (
        "reorder", "queue", st["id"], change["reason"])
    assert record["action"].startswith(f"{kind} {st['id']}")
    entry = ST.load(world.cfg)["entries"][change["id"]]
    assert (entry["status"], entry["by"]) == ("applied", "ordering")


def test_the_added_wait_holds_in_the_same_ticks_admission(world, monkeypatch):
    share(world)
    set_mode(world.cfg)
    seen = {}

    def pick(backlog, busy, slots, readiness):
        seen.update({s["id"]: readiness(s)[0] for s in backlog})
        return []

    monkeypatch.setattr(Q, "pick_admissions", pick)
    Q.tick(world.cfg)
    assert seen[cid(world.cfg, "SPEC-0002")] is False
    assert seen[cid(world.cfg, "SPEC-0001")] is True


def test_only_the_tick_applies_and_a_cli_refresh_does_not_swallow_the_pass(world):
    share(world)
    set_mode(world.cfg)
    before = states(world.cfg)
    nw("order")
    nw("order", "apply")                                    # a dry run
    ST.refresh(world.cfg)                                   # as dismiss and the dashboard do
    assert states(world.cfg) == before and changes(world.cfg) == []
    tick(world.cfg)
    assert len(changes(world.cfg)) == 1
    rec = ST.load(world.cfg)
    assert rec["auto_key"] == rec["key"]


# ---- a person's change stays ------------------------------------------------------------------

def entry_status(cfg, change):
    return ST.load(cfg)["entries"][change["id"]]["status"]


def test_a_removed_added_wait_is_not_added_again_also_with_changed_files(world):
    change = applied(world, "add_wait")
    target = change["campaign"]
    nw("after", target, "--remove", change["other"], "--yes")
    tick(world.cfg)
    assert entry_status(world.cfg, change) == "dismissed"
    assert changes(world.cfg)[0]["status"] == "dismissed" and changes(world.cfg)[0]["by"] == "human"
    share(world, "src/other.py")
    _write(world.repo, "src/other.py", "x = 1\n")
    _git(world.repo, "add", "-A")
    _git(world.repo, "commit", "-q", "-m", "another shared file")
    tick(world.cfg)
    assert refs(S.read_state(world.cfg, target)) == [] and len(changes(world.cfg)) == 1


@pytest.mark.parametrize("kind", ["prioritize", "drop_wait"])
def test_a_persons_priority_or_restored_wait_stays(world, kind):
    change = applied(world, kind)
    target = change["campaign"]
    if kind == "prioritize":
        nw("prioritize", target, "2", "--yes")
    else:
        nw("after", target, "--add", "SPEC-0001", "--yes")
    before = states(world.cfg)
    tick(world.cfg)
    tick(world.cfg)
    assert states(world.cfg) == before
    assert changes(world.cfg)[0]["status"] == "dismissed"
    assert entry_status(world.cfg, change) == "dismissed"


def test_a_value_changed_by_no_person_marks_the_change_replaced(world):
    change = applied(world, "prioritize")
    nw("prioritize", change["campaign"], "2", "--by", "conductor", "--yes")
    ST.refresh(world.cfg)
    assert changes(world.cfg)[0]["status"] == "replaced"
    (item,) = ST.undo(world.cfg, [change["id"]])["items"]
    assert (item["status"], item["reason"]) == ("refused", "changed since nw made it")


# ---- undo ------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", SETUPS)
def test_an_agents_undo_restores_and_is_never_redone(world, kind):
    SETUPS[kind](world)
    st = campaign(world.cfg, target_spec(kind))
    had, priority = refs(st), st.get("priority")
    change = applied_again(world)
    out = json.loads(nw("order", "undo", "--by", "conductor", "--json"))   # the newest, no ids
    assert [(i["id"], i["status"]) for i in out["items"]] == [(change["id"], "undone")]
    st = campaign(world.cfg, target_spec(kind))
    assert (refs(st), st.get("priority")) == (had, priority)
    assert (changes(world.cfg)[0]["status"], changes(world.cfg)[0]["by"]) == ("undone",
                                                                             "conductor")
    assert entry_status(world.cfg, change) == "dismissed"
    (record,) = decided(world.cfg, "ordering.undo")
    assert (record["kind"], record["by"], record["campaign"]) == ("reorder", "conductor",
                                                                 st["id"])
    if kind == "add_wait":
        assert st["after_removed"][0]["by"] == "conductor"
        share(world, "README.md")                           # other deciding facts, another id
    elif kind == "drop_wait":
        assert Q.after_entries(st)[0]["by"] == "conductor"
        world.files = {"SPEC-0001": ["src/c.py"], "SPEC-0002": ["src/d.py"]}
    before = states(world.cfg)
    tick(world.cfg)
    tick(world.cfg)
    assert states(world.cfg) == before and len(changes(world.cfg)) == 1


def applied_again(world):
    set_mode(world.cfg)
    tick(world.cfg)
    (change,) = changes(world.cfg)
    return change


def test_a_persons_undo_is_locked_and_the_listing_shows_the_change(world):
    change = applied(world, "add_wait")
    listed = json.loads(nw("order", "list", "--json"))
    assert [c["id"] for c in listed["changes"]] == [change["id"]]
    text = nw("order")
    assert "changed by nw:" in text and change["id"] in text
    ids = complete_order_change_id(SimpleNamespace(obj=world.cfg, parent=None), None, "")
    assert [i.value for i in ids] == [change["id"]]
    out = nw("order", "undo", change["id"])
    assert f"{change['id']}  {change['campaign']}" in out and "undone" in out
    st = campaign(world.cfg, "SPEC-0002")
    assert st["after_removed"][0]["by"] == "human"
    assert "changed by nw" not in nw("order")
    again = CliRunner().invoke(cli, ["queue", "order", "undo", change["id"]])
    assert again.exit_code == 1 and "it is undone" in again.output


def test_undo_refuses_without_writing(world):
    change = applied(world, "add_wait")
    before = (states(world.cfg), changes(world.cfg))
    with pytest.raises(ValueError, match="bad --by"):
        ST.undo(world.cfg, by="implementer:x")
    assert (states(world.cfg), changes(world.cfg)) == before
    (item,) = ST.undo(world.cfg, ["ffffffffffff"])["items"]
    assert (item["status"], item["reason"]) == ("refused", "unknown id")
    (item,) = ST.undo(world.cfg, [change["id"]], project="Other")["items"]
    assert item["reason"] == "not a change of Other"
    both = CliRunner().invoke(cli, ["queue", "order", "undo", change["id"], "--all"])
    assert both.exit_code == 2
    set_state(world.cfg, "SPEC-0002", "IMPLEMENTING")
    assert ST.listed_changes(world.cfg, ST.load(world.cfg)) == []
    (item,) = ST.undo(world.cfg, [change["id"]])["items"]
    assert item["status"] == "refused" and "already started" in item["reason"]
    none = CliRunner().invoke(cli, ["queue", "order", "undo"])
    assert none.exit_code == 1 and "no change to undo" in none.output


def test_a_parked_campaigns_change_can_be_undone(world):
    applied(world, "add_wait")
    set_state(world.cfg, "SPEC-0002", "PARKED")
    assert ST.undo(world.cfg, project="Other")["items"] == []          # none listed there
    nw("order", "undo", "--all", "--by", "conductor", "--for-human", "--why", "asked")
    st = campaign(world.cfg, "SPEC-0002")
    assert refs(st) == [] and st["after_removed"][0]["for_human"] is True
    assert st["after_removed"][0]["why"] == "asked"


def test_a_tick_leaves_a_held_record_lock_alone(world):
    share(world)
    set_mode(world.cfg)
    with ST._locked(world.cfg):
        tick(world.cfg)
    assert refs(campaign(world.cfg, "SPEC-0002")) == []
    tick(world.cfg)
    assert refs(campaign(world.cfg, "SPEC-0002"))


def test_a_locked_wait_is_not_dropped_though_the_facts_did_not_say(world, monkeypatch):
    wait_to_drop(world)
    st = campaign(world.cfg, "SPEC-0002")
    real = ST._allowed

    def a_person_sets_it_first(cfg, facts_, result):
        nw("after", st["id"], "--add", "SPEC-0001", "--yes")    # after the facts were read
        return real(cfg, facts_, result)

    monkeypatch.setattr(ST, "_allowed", a_person_sets_it_first)
    set_mode(world.cfg)
    tick(world.cfg)
    assert refs(campaign(world.cfg, "SPEC-0002")) == ["SPEC-0001"] and changes(world.cfg) == []


# ---- pending, old records, the change key ------------------------------------------------------

@pytest.mark.parametrize("written", [True, False])
def test_an_interrupted_write_is_settled(world, monkeypatch, written):
    share(world)
    set_mode(world.cfg)
    real = ST._apply_one

    def interrupted(cfg, result, **kw):
        if written:
            real(cfg, result, **kw)
        raise KeyboardInterrupt

    monkeypatch.setattr(ST, "_apply_one", interrupted)
    with pytest.raises(KeyboardInterrupt):
        tick(world.cfg)
    assert [c["status"] for c in changes(world.cfg)] == ["pending"] and decided(world.cfg) == []
    monkeypatch.setattr(ST, "_apply_one", real)
    ST.refresh(world.cfg)
    assert [c["status"] for c in changes(world.cfg)] == (["made"] if written else [])
    assert len(decided(world.cfg)) == written


def test_a_failed_edit_leaves_no_record_and_costs_the_tick_nothing(world, monkeypatch):
    share(world)
    set_mode(world.cfg)

    def fail(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(ST, "_apply_one", fail)
    journal = []
    monkeypatch.setattr(Q, "journal", lambda cfg, kind, **f: journal.append((kind, f["error"])))
    tick(world.cfg)
    assert changes(world.cfg) == [] and journal == [("ordering_failed", "OSError: disk")]


def test_a_failed_decision_keeps_the_change(world, monkeypatch):
    def fail(*a, **k):
        raise OSError("log")

    monkeypatch.setattr(D, "record", fail)
    applied(world, "add_wait")
    assert refs(campaign(world.cfg, "SPEC-0002"))


def test_a_record_without_changes_reads_as_none(world):
    ST.refresh(world.cfg)
    rec = ST.load(world.cfg)
    rec.pop("changes", None)
    ST.record_path(world.cfg).write_text(json.dumps(rec))
    assert ST.listed_changes(world.cfg, ST.load(world.cfg)) == []
    assert json.loads(nw("order", "list", "--json"))["changes"] == []
    ST.record_path(world.cfg).write_text(json.dumps({**rec, "changes": [{"status": "odd"}]}))
    with pytest.raises(ST.RecordError):
        ST.load(world.cfg)


def test_a_place_moves_the_change_key(world):
    before = ST.change_key(world.cfg)
    OH.move(world.cfg, cid(world.cfg, "SPEC-0002"), cid(world.cfg, "SPEC-0001"))
    moved = ST.change_key(world.cfg)
    OH.undo(world.cfg)
    assert moved != before and ST.change_key(world.cfg) != moved


# ---- stated facts and suggestions -------------------------------------------------------------

def sid(n):
    return f"SPEC-{n:04d}-20261225-aaaa"


@pytest.fixture
def bare(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path, make_repo(tmp_path), script(tmp_path, []))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    set_mode(cfg)
    set_slots(cfg, 1)
    return cfg


def queued(cfg, n, *, state="QUEUED", project=MT, **extra):
    S.write_state(cfg, sid(n), {"id": sid(n), "state": state, "project": project,
                                "spec_id": f"SPEC-{n:04d}", "priority": 3,
                                "idea": {"id": f"IDEA-{n}"},
                                "created_at": f"2026-01-{n:02d}T00:00:00+00:00", **extra},
                  place=True)


def entry(n, project=MT, **kw):
    out = camp(n, **kw)
    out.update(id=sid(n), project=project, spec_id=f"SPEC-{n:04d}")
    return out


def raise_to(n, priority, project=MT, **extra):
    return {"id": f"{n:012x}", "rule": "chain_first", "project": project, "target": sid(n),
            "other": None, "edit": {"prioritize": {"campaign": sid(n), "priority": priority}},
            "reason": f"raise {n}", "never_automatic": False, "locked": False, **extra}


def state_facts(monkeypatch, numbers, results, modes=None, projects=None):
    """`compute` answers with these campaigns and suggestions."""
    projects = projects or {}

    def compute(cfg, rec, progress=None):
        got = facts(*(entry(n, projects.get(n, MT)) for n in numbers))
        got["modes"] = modes or {MT: "auto"}
        gone = ST.dismissed(rec) if rec else set()
        return got, {"suggestions": [r for r in results if r["id"] not in gone], "notices": []}

    monkeypatch.setattr(ST, "compute", compute)


def priorities(cfg, *numbers):
    return [S.read_state(cfg, sid(n))["priority"] for n in numbers]


def test_only_the_auto_projects_targets_change(bare, monkeypatch):
    queued(bare, 1)
    queued(bare, 2, project="Other")
    state_facts(monkeypatch, [1, 2], [raise_to(2, 2, "Other"), raise_to(1, 2)],
                modes={MT: "auto", "Other": "suggest"}, projects={2: "Other"})
    tick(bare)
    assert priorities(bare, 1, 2) == [2, 3]


@pytest.mark.parametrize("state,extra,result", [
    ("QUEUED", {}, {"never_automatic": True}),
    ("QUEUED", {}, {"locked": True}),
    ("PARKED", {}, {}),
    ("QUEUED", {"priority_set": {"by": "human"}}, {}),      # set after the facts were read
    ("QUEUED", {"place": {"band": 3, "seq": 1, "moved": False}}, {}),
])
def test_an_ineligible_suggestion_is_not_applied(bare, monkeypatch, state, extra, result):
    queued(bare, 1, state=state, **extra)
    state_facts(monkeypatch, [1], [raise_to(1, 2, **result)])
    before = states(bare)
    tick(bare)
    assert states(bare) == before and changes(bare) == []
    rec = ST.load(bare)
    assert rec["auto_key"] == rec["key"]


@pytest.mark.parametrize("place,priority", [
    ({"band": 3, "seq": 1, "moved": False}, 2),             # the target is behind it: would pass
    ({"band": 4, "seq": 1, "moved": False}, 5),             # the target is ahead: would drop
])
def test_a_priority_change_passes_no_placed_campaign(bare, monkeypatch, place, priority):
    queued(bare, 1)
    queued(bare, 2, place=place)
    state_facts(monkeypatch, [1, 2], [raise_to(1, priority)])
    before = states(bare)
    tick(bare)
    assert states(bare) == before and changes(bare) == []


def test_a_priority_change_beside_a_placed_campaign_it_does_not_pass(bare, monkeypatch):
    queued(bare, 1)
    place = {"band": 1, "seq": 1, "moved": True}
    queued(bare, 2, place=place)
    state_facts(monkeypatch, [1, 2], [raise_to(1, 2)])
    tick(bare)
    assert priorities(bare, 1) == [2] and S.read_state(bare, sid(2))["place"] == place


@pytest.mark.parametrize("edit", [
    {"add_wait": {"campaign": sid(2), "ref": sid(1)}},
    {"drop_wait": {"campaign": sid(2), "ref": "IDEA-9", "add": [sid(1)]}},
])
@pytest.mark.parametrize("removed", [True, False])
def test_a_wait_a_person_removed_is_not_added_also_under_another_id(bare, monkeypatch, edit,
                                                                    removed):
    """The removal is under the idea id, the suggestion under the campaign id; without the
    removal the same suggestion is applied."""
    queued(bare, 1)
    queued(bare, 2, after=[{"ref": "IDEA-9", "kind": "idea", "by": "conductor"}],
           after_removed=[{"ref": "IDEA-1", "by": "human"}] if removed else [])
    state_facts(monkeypatch, [1, 2], [{**raise_to(2, 2), "edit": edit}])
    before = states(bare)
    tick(bare)
    assert (states(bare) == before, len(changes(bare))) == (removed, 0 if removed else 1)


def test_a_result_id_is_applied_at_most_once(bare, monkeypatch):
    queued(bare, 1)
    state_facts(monkeypatch, [1], [raise_to(1, 2)])
    tick(bare)
    nw("prioritize", sid(1), "3", "--by", "conductor", "--yes")         # unlocked: replaced
    tick(bare)
    tick(bare)
    assert priorities(bare, 1) == [3] and [c["status"] for c in changes(bare)] == ["replaced"]


def test_a_pass_makes_ten_changes_and_the_next_tick_continues(bare, monkeypatch):
    numbers = list(range(1, 13))
    for n in numbers:
        queued(bare, n)
    state_facts(monkeypatch, numbers, [raise_to(n, 2) for n in numbers])
    tick(bare)
    assert len(changes(bare)) == 10 and "auto_key" not in ST.load(bare)
    tick(bare)
    rec = ST.load(bare)
    assert len(rec["changes"]) == 12 and rec["auto_key"] == rec["key"]
    assert len(decided(bare)) == 12
    out = ST.undo(bare, all_=True)
    assert [i["id"] for i in out["items"]] == [c["id"] for c in reversed(rec["changes"])]
    assert {i["status"] for i in out["items"]} == {"undone"}
    assert priorities(bare, *numbers) == [3] * 12


def test_undo_goes_on_after_a_refused_id(bare, monkeypatch):
    for n in (1, 2):
        queued(bare, n)
    state_facts(monkeypatch, [1, 2], [raise_to(1, 2), raise_to(2, 2)])
    tick(bare)
    out = ST.undo(bare, ["ffffffffffff", f"{1:012x}"])
    assert [i["status"] for i in out["items"]] == ["refused", "undone"]
    assert priorities(bare, 1, 2) == [3, 2]


# ---- reversals and repeats, on facts alone ------------------------------------------------------

def auto_facts(*camps):
    got = facts(*camps)
    got["modes"] = {"P": "auto"}
    return got


def suggested(edit, rid="new"):
    ((_kind, args),) = edit.items()
    return {"id": rid, "project": "P", "edit": edit, "target": args["campaign"],
            "never_automatic": False, "locked": False}


def earlier(f, edit, campaign, other=None, added=(), status="made", **kw):
    return {"id": "old", "campaign": campaign, "project": "P", "edit": edit, "other": other,
            "added": list(added), "status": status,
            "basis": ST._basis(f, edit, campaign, "P", other, list(added)), **kw}


def add(c, ref):
    return {"add_wait": {"campaign": c, "ref": ref}}


def drop(c, ref, *adds):
    return {"drop_wait": {"campaign": c, "ref": ref, "add": list(adds)}}


@pytest.mark.parametrize("change,result", [
    (("add_wait", "C2", "IDEA-1", ["IDEA-1"]), drop("C2", "IDEA-1")),      # drop an added one
    (("drop_wait", "C2", "IDEA-1", []), add("C2", "SPEC-1")),              # add a dropped one
    (("add_wait", "C2", "IDEA-1", ["IDEA-1"]), add("C1", "IDEA-2")),       # the pair swapped
])
def test_a_wait_is_reversed_only_on_changed_facts(change, result):
    f = auto_facts(camp(1), camp(2))
    kind, campaign_, other, added = change
    rec = {"changes": [earlier(f, kind, campaign_, other, added)]}
    assert not ST._eligible(rec, f, suggested(result))
    f["campaigns"]["C1"]["scout_files"] = ["src/new.py"]
    assert ST._eligible(rec, f, suggested(result))


def test_only_the_newest_change_of_a_pair_counts():
    f = auto_facts(camp(1), camp(2))
    old = earlier(f, "add_wait", "C2", "IDEA-1", ["IDEA-1"])
    newer = {**earlier(f, "drop_wait", "C2", "IDEA-1"), "id": "newer"}
    assert ST._reversed([old, newer], f, suggested(drop("C2", "IDEA-1"))) == []
    assert ST._reversed([old, newer], f, suggested(add("C2", "IDEA-1"))) == [newer]


def test_a_priority_is_moved_back_only_on_changed_facts():
    f = auto_facts(camp(1), camp(2, after=["IDEA-1"]))
    f["campaigns"]["C1"]["priority"] = 2
    change = earlier(f, "prioritize", "C1", **{"from": 3, "to": 2})
    back = suggested({"prioritize": {"campaign": "C1", "priority": 3}})
    onward = suggested({"prioritize": {"campaign": "C1", "priority": 1}})
    assert not ST._eligible({"changes": [change]}, f, back)
    assert ST._eligible({"changes": [change]}, f, onward)
    f["campaigns"]["C2"]["priority"] = 1
    assert ST._eligible({"changes": [change]}, f, back)
    f["campaigns"]["C2"].update(priority=3, for_human=True)    # only `for_human` differs now
    assert ST._eligible({"changes": [change]}, f, back)


@pytest.mark.parametrize("status", ["undone", "dismissed"])
def test_an_undone_or_dismissed_edit_is_not_made_again_under_any_id(status):
    f = auto_facts(camp(1, aliases=["IDEA-70"]), camp(2), camp(3))
    rec = {"changes": [earlier(f, "add_wait", "C2", "IDEA-1", ["IDEA-1"], status=status)]}
    f["campaigns"]["C1"]["scout_files"] = ["src/new.py"]            # the facts changed
    for ref in ("IDEA-1", "SPEC-1", "C1", "IDEA-70"):
        assert not ST._eligible(rec, f, suggested(add("C2", ref))), ref
    assert ST._eligible(rec, f, suggested(add("C2", "IDEA-3")))
    assert ST._eligible(rec, f, suggested(add("C3", "IDEA-1")))
    raised = suggested({"prioritize": {"campaign": "C2", "priority": 2}})
    assert ST._eligible(rec, f, raised)
    again = {"changes": [earlier(f, "prioritize", "C2", status=status, **{"from": 3, "to": 2})]}
    assert not ST._eligible(again, f, raised)
    dropped = {"changes": [earlier(f, "drop_wait", "C2", "IDEA-1", status=status)]}
    assert not ST._eligible(dropped, f, suggested(drop("C2", "SPEC-1")))


# ---- the replay -------------------------------------------------------------------------------

def replay(bare, monkeypatch):
    """The fixture's four campaigns on the temporary queue, one tick in mode `auto`."""
    doc = json.loads(FIXTURE.read_text())
    by_idea = {c["idea"]: sid(c["n"]) for c in doc["campaigns"]}
    for c in doc["campaigns"]:
        queued(bare, c["n"], idea={"id": c["idea"]},
               after=[{"ref": r, "kind": "idea", "by": "conductor"} for r in c["after"]])

    def gather(cfg, progress=None):
        camps = []
        for c in doc["campaigns"]:
            st = S.read_state(cfg, sid(c["n"]))
            after = Q.after_entries(st)
            e = entry(c["n"], files=c["files"], idea={"id": c["idea"]})
            e.update(after=after, after_removed=st.get("after_removed") or [],
                     waits={a["ref"]: [a["ref"]] for a in after})
            camps.append(e)
        got = facts(*camps)
        got["modes"] = {MT: "auto"}
        for waiting, on in doc["needs"]:
            got["needs"][by_idea[waiting]][by_idea[on]] = "yes"
        return got, None

    monkeypatch.setattr(F, "gather", gather)
    tick(bare)

    def waits():
        return {c["idea"]: [[a["kind"], a["ref"]]
                            for a in Q.after_entries(S.read_state(bare, sid(c["n"])))]
                for c in doc["campaigns"]}

    return doc, by_idea, waits


def test_the_2026_12_25_replay_ends_as_applying_by_hand(bare, monkeypatch):
    doc, by_idea, waits = replay(bare, monkeypatch)
    assert waits() == {idea: [[kind, by_idea[ref] if kind == "campaign" else ref] for kind, ref in rows]
                   for idea, rows in doc["expected"].items()}
    assert [c["edit"] for c in changes(bare)] == ["drop_wait", "drop_wait"]


def test_a_person_removing_the_wait_a_drop_added_dismisses_the_drop(bare, monkeypatch):
    _doc, by_idea, _waits = replay(bare, monkeypatch)
    (change,) = [c for c in changes(bare) if c["added"]]
    assert change["campaign"] == by_idea["IDEA-1606"] and change["other"] == "IDEA-1629"
    nw("after", change["campaign"], "--remove", change["added"][0], "--yes")
    ST.refresh(bare)
    (now,) = [c for c in changes(bare) if c["id"] == change["id"]]
    assert (now["status"], now["by"]) == ("dismissed", "human")


def test_undoing_a_drop_restores_the_wait_and_removes_what_it_added(bare, monkeypatch):
    doc, by_idea, waits = replay(bare, monkeypatch)
    (change,) = [c for c in changes(bare) if c["added"]]
    # the temporary queue has no org ideas for `after` to resolve against
    monkeypatch.setattr(Q, "resolve_after", lambda cfg, add, **kw: [
        {"ref": r, "kind": "idea" if r.startswith("IDEA-") else "campaign"} for r in add])
    (item,) = ST.undo(bare, [change["id"]])["items"]
    assert item["status"] == "undone", item
    assert waits()["IDEA-1606"] == [["idea", "IDEA-1629"]]


def test_undo_without_ids_takes_only_the_newest_change(bare, monkeypatch):
    for n in (1, 2):
        queued(bare, n)
    state_facts(monkeypatch, [1, 2], [raise_to(1, 2), raise_to(2, 2)])
    tick(bare)
    older, newest = changes(bare)
    out = json.loads(nw("order", "undo", "--by", "conductor", "--json"))
    assert [(i["id"], i["status"]) for i in out["items"]] == [(newest["id"], "undone")]
    assert S.read_state(bare, newest["campaign"])["priority"] == 3
    assert S.read_state(bare, older["campaign"])["priority"] == 2
    assert [c["status"] for c in changes(bare)] == ["made", "undone"]


@pytest.mark.parametrize("kind", ["add_wait", "drop_wait"])
def test_a_ticks_own_basis_holds_back_the_reversal_until_the_facts_change(world, monkeypatch,
                                                                          kind):
    change = applied(world, kind)
    target, ref = change["campaign"], change["other"]
    reversal = drop(target, ref) if kind == "add_wait" else add(target, ref)
    offered = {**suggested(reversal, "f" * 12), "project": MT, "rule": "stated", "other": ref,
               "reason": "the reversal"}
    real = ST.compute

    def compute(cfg, rec, progress=None):
        got, found = real(cfg, rec, progress=progress)
        return got, {**found, "suggestions": [offered]}

    monkeypatch.setattr(ST, "compute", compute)
    had = refs(S.read_state(world.cfg, target))

    def tick_after_a_new_key(priority):
        """A priority moves the change key and is no part of a wait edit's basis."""
        before = ST.load(world.cfg)["auto_key"]
        nw("prioritize", cid(world.cfg, "SPEC-0001"), priority, "--by", "conductor", "--yes")
        tick(world.cfg)
        rec = ST.load(world.cfg)
        assert rec["auto_key"] == rec["key"] != before         # the pass ran

    tick_after_a_new_key("2")
    assert refs(S.read_state(world.cfg, target)) == had and len(changes(world.cfg)) == 1
    world.files = {"SPEC-0001": ["src/changed.py"], "SPEC-0002": ["src/b.py"]}
    tick_after_a_new_key("4")
    assert refs(S.read_state(world.cfg, target)) == ([] if kind == "add_wait" else [ref])
    assert [c["id"] for c in changes(world.cfg)] == [change["id"], offered["id"]]


# ---- SPEC-0837: ordering's own waits -----------------------------------------------------------

OWN = {"by": "ordering"}
APART = {"SPEC-0001": ["src/a.py"], "SPEC-0002": ["src/b.py"]}


def own_wait(world, *, by="ordering"):
    """SPEC-0002 waits for SPEC-0001, set by `by`; the two are apart."""
    world.files = dict(APART)
    st = campaign(world.cfg, "SPEC-0002")
    Q.apply_after(world.cfg, Q.plan_after(world.cfg, st["id"], add=["SPEC-0001"], by=by))
    return st["id"]


@pytest.mark.parametrize("placed", [False, True])
@pytest.mark.parametrize("mode", ["auto", "suggest"])
def test_a_lapsed_own_wait_is_removed_logged_and_can_be_undone(world, mode, placed):
    target = own_wait(world)
    if placed:                                      # a place set by hand (SPEC-0802)
        st = S.read_state(world.cfg, target)
        S.write_state(world.cfg, target, {**st, "place": {"band": 3, "seq": 1, "moved": True}},
                      place=True)
        assert OH.place_of(S.read_state(world.cfg, target))
    set_mode(world.cfg, mode)
    tick(world.cfg)
    assert refs(S.read_state(world.cfg, target)) == []
    (change,) = changes(world.cfg)
    assert (change["edit"], change["status"], change["added"]) == ("drop_wait", "made", [])
    (record,) = decided(world.cfg)
    assert record["campaign"] == target and "no longer share a file" in record["rationale"]
    (item,) = json.loads(nw("order", "undo", "--by", "conductor", "--json"))["items"]
    assert item["status"] == "undone", item
    assert refs(S.read_state(world.cfg, target)) == ["SPEC-0001"]
    tick(world.cfg)                                 # the undone wait is the conductor's
    assert refs(S.read_state(world.cfg, target)) == ["SPEC-0001"]


def test_a_tick_removes_a_lapsed_wait_a_cli_refresh_has_seen(world):
    """In `suggest` mode the key has not moved since the refresh; the pass still runs."""
    target = own_wait(world)
    ST.refresh(world.cfg)
    assert refs(S.read_state(world.cfg, target)) == ["SPEC-0001"]
    tick(world.cfg)
    assert refs(S.read_state(world.cfg, target)) == []


@pytest.mark.parametrize("mode,by", [("off", "ordering"), ("suggest", "conductor")])
def test_a_tick_keeps_a_wait_that_is_not_orderings_to_remove(world, mode, by):
    target = own_wait(world, by=by)
    set_mode(world.cfg, mode)
    tick(world.cfg)
    assert refs(S.read_state(world.cfg, target)) == ["SPEC-0001"] and changes(world.cfg) == []


def test_suggest_mode_applies_only_the_lapsed_results(bare, monkeypatch):
    queued(bare, 1)
    queued(bare, 2, after=[{"ref": sid(1), "kind": "campaign", **OWN}])
    lapsed = {**raise_to(2, 2), "id": "a" * 12, "own_lapsed": True,
              "edit": {"drop_wait": {"campaign": sid(2), "ref": sid(1), "add": []}}}
    set_mode(bare, "suggest")
    state_facts(monkeypatch, [1, 2], [raise_to(1, 2), lapsed], modes={MT: "suggest"})
    tick(bare)
    assert [c["id"] for c in changes(bare)] == [lapsed["id"]]
    assert priorities(bare, 1) == [3] and refs(S.read_state(bare, sid(2))) == []


@pytest.mark.parametrize("by", ["conductor", None])
def test_a_lapsed_result_removes_only_a_wait_that_is_still_orderings(bare, monkeypatch, by):
    """The wait was replaced by another's (`None`: removed) after the facts were read."""
    queued(bare, 1)
    after = [{"ref": sid(1), "kind": "campaign", "by": by}] if by else []
    queued(bare, 2, after=after)
    lapsed = {**raise_to(2, 2), "own_lapsed": True,
              "edit": {"drop_wait": {"campaign": sid(2), "ref": sid(1), "add": []}}}
    state_facts(monkeypatch, [1, 2], [lapsed])
    before = states(bare)
    tick(bare)
    assert states(bare) == before and changes(bare) == []


def test_a_lapsed_result_is_held_back_by_an_undo_and_by_nothing_else_that_auto_has():
    f = auto_facts(camp(1), camp(2))
    result = {**suggested(drop("C2", "IDEA-1")), "own_lapsed": True}
    added = earlier(f, "add_wait", "C2", "IDEA-1", ["IDEA-1"])
    f["modes"] = {"P": "suggest"}
    assert ST._eligible({"changes": [added]}, f, result)           # a reversal on the same facts
    assert not ST._eligible({"changes": [added]}, f, {**result, "own_lapsed": False})
    undone = earlier(f, "drop_wait", "C2", "IDEA-1", status="undone")
    assert not ST._eligible({"changes": [undone]}, f, result)
    assert not ST._eligible({"changes": [{**added, "id": result["id"]}]}, f, result)


def lapsed(f):
    return [(r["target"], r["edit"]["drop_wait"]) for r in removals(f) if r.get("own_lapsed")]


def own_pair(*, yes=(), one=None, **two):
    """C2 after IDEA-1 by ordering."""
    return facts(camp(1, **(one or {})), camp(2, after=["IDEA-1"], by=OWN, **two), yes=yes)


@pytest.mark.parametrize("needs", [None, "no", "unsure"])
def test_a_wait_between_two_that_are_apart_has_lapsed(needs):
    f = own_pair()
    f["needs"] = {"C2": {"C1": needs}} if needs else {}
    (result,) = removals(f)                         # no second result of `_drop_wait`
    assert result["own_lapsed"] and result["locked"] is False
    assert result["edit"] == {"drop_wait": {"campaign": "C2", "ref": "IDEA-1", "add": []}}
    assert "then waits for nothing" in result["reason"]


def test_the_result_of_a_later_wait_on_the_same_ref_has_a_new_id():
    ids = [removals(facts(camp(1), camp(2, after=["IDEA-1"], by={**OWN, "at": at})))[0]["id"]
           for at in ("t1", "t2")]
    assert ids[0] != ids[1]


@pytest.mark.parametrize("make", [
    lambda: own_pair(files=["src/1.py"]),                                   # a shared file
    lambda: own_pair(one={"added": ["src/new.py"]}, named=["src/new.py"]),  # names an added file
    lambda: own_pair(text="This needs IDEA-1."),                            # names a part
    lambda: own_pair(yes=[(2, 1)]),                                         # the scout
    lambda: own_pair(files=[]),                                             # unknown footprints
    lambda: own_pair(one={"files": []}),
    lambda: own_pair(depends_on=["SPEC-1"]),
    lambda: own_pair(one={"remainders": [part(ref=None)]}),                 # an unfiled part
    lambda: facts(camp(2, after=["IDEA-99"], by=OWN)),                      # no campaign
    lambda: facts(camp(1), camp(2, after=["IDEA-1"],                        # a person's behalf
                                by={**OWN, "for_human": True})),
    lambda: facts(camp(1), camp(2, after=["IDEA-1"], by={"by": "conductor"})),
    lambda: facts(camp(1), camp(2, after=["IDEA-1"], by=OWN),               # a released pair
                  camp(3, after=["IDEA-2"], files=["src/1.py"])),
])
def test_an_own_wait_is_kept(make):
    assert lapsed(make()) == []


def removed(at="t1", ref="IDEA-1", by="conductor", **kw):
    return {"ref": ref, "by": by, "at": at, **kw}


def after_removal(one=("src/a.py",), two=("src/a.py",), record=None, holder=2):
    """C1 and C2 with a removal record on `holder`, its baseline taken now."""
    record = record or removed(ref=f"IDEA-{3 - holder}")
    kw = {holder: {"after_removed": [record]}}
    f = facts(camp(1, files=list(one), **kw.get(1, {})), camp(2, files=list(two), **kw.get(2, {})))
    f["removed"] = O.baselines(f, {})
    return f


def waits_offered(f):
    return [r for r in O.compute(f)["suggestions"] if r["edit"].get("add_wait")]


def grow(f, *paths):
    for cid in ("C1", "C2"):
        f["campaigns"][cid]["scout_files"] = list(paths)


@pytest.mark.parametrize("holder", [1, 2])
def test_a_removed_wait_stays_removed_until_the_two_share_a_new_file(holder):
    f = after_removal(("src/a.py", "src/b.py"), ("src/a.py", "src/b.py"), holder=holder)
    assert list(f["removed"].values()) == [["src/a.py", "src/b.py"]]
    assert waits_offered(f) == []
    grow(f, "src/a.py")                                             # the set shrinks
    f["campaigns"]["C2"]["text"] = "another text"
    assert waits_offered(f) == []
    grow(f, "src/a.py", "src/c.py")
    (result,) = waits_offered(f)
    f["campaigns"][f"C{holder}"]["after_removed"] = []
    (plain,) = waits_offered(f)
    assert result["id"] != plain["id"]


def test_the_baseline_holds_named_files_in_both_directions():
    f = facts(camp(1, added=["src/x.py"], named=["src/y.py"]),
              camp(2, added=["src/y.py"], named=["src/x.py"],
                   after_removed=[removed()]))
    assert list(O.baselines(f, {}).values()) == [["src/x.py", "src/y.py"]]


@pytest.mark.parametrize("record", [removed(by="human"), removed(for_human=True)])
def test_a_wait_a_person_removed_stays_removed_also_after_a_new_file(record):
    f = after_removal(record=record)
    assert f["removed"] == {}
    grow(f, "src/a.py", "src/new.py")
    assert waits_offered(f) == []


def test_a_wait_ordering_removed_itself_has_no_baseline():
    f = after_removal(record=removed(by="ordering"))
    assert f["removed"] == {} and len(waits_offered(f)) == 1


def test_a_baseline_is_taken_once_and_dropped_with_its_record():
    f = after_removal()
    seen = {**f["removed"], "C9 IDEA-9 t0": ["gone"]}
    grow(f, "src/a.py", "src/new.py")
    assert O.baselines(f, seen) == f["removed"]


def test_a_removal_of_a_ref_without_a_campaign_has_an_empty_baseline():
    f = facts(camp(2, after_removed=[removed(ref="IDEA-99")]))
    assert O.baselines(f, {}) == {"C2 IDEA-99 t1": []}


def test_a_parked_other_is_never_applied_automatically_after_new_files():
    f = facts(camp(1, "PARKED", resume_to="IMPLEMENTING", added=["src/n.py"]),
              camp(2, named=["src/n.py"], after_removed=[removed()]))
    f["modes"] = {"P": "auto"}
    f["removed"] = O.baselines(f, {})
    assert waits_offered(f) == []
    grow(f, "src/more.py")
    (result,) = waits_offered(f)
    assert result["never_automatic"] and not ST._eligible({"changes": []}, f, result)


def test_a_drop_does_not_add_a_removed_wait_back_until_the_two_share_a_new_file():
    """Dropping C3's wait on C2 would add C1 to C3, which others removed from C3."""
    f = facts(camp(1), camp(2, after=["IDEA-1"]),
              camp(3, after=["IDEA-2"], after_removed=[removed()]), yes=[(3, 1)])
    assert [r["edit"]["drop_wait"]["add"] for r in removals(f)] == [["C1"]]
    f["removed"] = O.baselines(f, {})
    assert [r for r in removals(f) if r["target"] == "C3"] == []
    for cid in ("C1", "C3"):
        f["campaigns"][cid]["scout_files"] = ["src/new.py"]
    assert [r["edit"]["drop_wait"]["add"] for r in removals(f)
            if r["target"] == "C3"] == [["C1"]]


@pytest.mark.parametrize("edit", [
    {"add_wait": {"campaign": sid(2), "ref": sid(1)}},
    {"drop_wait": {"campaign": sid(2), "ref": "IDEA-9", "add": [sid(1)]}},
])
@pytest.mark.parametrize("holder", [None, 1, 2])
def test_a_removal_made_during_the_pass_is_not_overwritten(bare, monkeypatch, edit, holder):
    """The state holds a removal the stated facts do not have; without one it is applied."""
    for n in (1, 2):
        extra = {"after_removed": [removed(ref=f"IDEA-{3 - n}")]} if holder == n else {}
        if n == 2:
            extra["after"] = [{"ref": "IDEA-9", "kind": "idea", "by": "conductor"}]
        queued(bare, n, **extra)
    state_facts(monkeypatch, [1, 2], [{**raise_to(2, 2), "edit": edit}])
    before = states(bare)
    tick(bare)
    assert (states(bare) == before, len(changes(bare))) == ((True, 0) if holder else (False, 1))


def test_an_old_record_gets_baselines_and_keeps_them_while_ordering_is_off(world):
    share(world)
    set_mode(world.cfg)
    tick(world.cfg)
    (change,) = changes(world.cfg)
    nw("after", change["campaign"], "--remove", change["other"], "--by", "conductor", "--yes")
    tick(world.cfg)
    rec = ST.load(world.cfg)
    assert rec["auto_key"] == rec["key"]        # nothing has moved: only the old record shows
    rec.pop("removed")
    ST.record_path(world.cfg).write_text(json.dumps(rec))
    tick(world.cfg)
    kept = ST.load(world.cfg)["removed"]
    assert list(kept.values()) == [["pyproject.toml"]]
    set_mode(world.cfg, "off")
    ST.refresh(world.cfg)
    assert ST.load(world.cfg)["removed"] == kept


@pytest.mark.parametrize("bad", [[], {"key": "a.py"}])
def test_an_unreadable_removed_map_is_refused(world, bad):
    ST.refresh(world.cfg)
    rec = ST.load(world.cfg)
    ST.record_path(world.cfg).write_text(json.dumps({**rec, "removed": bad}))
    with pytest.raises(ST.RecordError):
        ST.load(world.cfg)


# ---- SPEC-0837: a new file in common brings a removed wait back --------------------------------

def stated(bare, monkeypatch, overrides):
    """Real computation over the states, with `overrides[n]` as campaign n's facts."""
    def gather(cfg, progress=None):
        camps = []
        for n, kw in overrides.items():
            st = S.read_state(cfg, sid(n))
            after = Q.after_entries(st)
            e = entry(n, **kw)
            e.update(after=after, after_removed=st.get("after_removed") or [],
                     waits={a["ref"]: [a["ref"]] for a in after})
            camps.append(e)
        got = facts(*camps)
        got["modes"] = {MT: "auto"}
        return got, None

    monkeypatch.setattr(F, "gather", gather)
    monkeypatch.setattr(Q, "resolve_after", lambda cfg, add, **kw: [
        {"ref": r, "kind": "idea" if r.startswith("IDEA-") else "campaign"} for r in add])


def auto_tick_after_a_key_change(cfg, priority):
    """The stated facts are not in the change key; a priority of campaign 1 is."""
    S.write_state(cfg, sid(1), {**S.read_state(cfg, sid(1)), "priority": priority})
    tick(cfg)


@pytest.mark.parametrize("rule", ["shared", "named", "incomplete_prereq"])
def test_auto_applies_a_removed_wait_again_after_a_new_file_in_common(bare, monkeypatch, rule):
    one, two = {"files": ["src/a.py", "src/b.py"]}, {"files": ["src/a.py", "src/b.py"]}
    before = []
    if rule == "named":
        one, two = {"added": ["src/n.py"], "files": ["src/1.py"]}, {"named": ["src/n.py"]}
    camps = {1: one, 2: two}
    if rule == "incomplete_prereq":         # 2 waits for 1 and names the part 3 builds
        before = [{"ref": "IDEA-1", "kind": "idea", "by": "human"}]
        camps = {1: {"files": ["src/1.py"],
                     "remainders": [part(ref="IDEA-3", campaign=sid(3))]},
                 2: {"files": ["src/2.py"], "text": "Needs IDEA-3."},
                 3: {"files": ["src/3.py"]}}
    queued(bare, 1)
    queued(bare, 2, after=before)
    if 3 in camps:
        queued(bare, 3)
    stated(bare, monkeypatch, camps)
    auto_tick_after_a_key_change(bare, 3)
    (first,) = changes(bare)
    had = [e["ref"] for e in before]
    assert first["edit"] == "add_wait" and refs(S.read_state(bare, sid(2))) == had + first["added"]
    if rule == "shared":                    # the set the removal sees is smaller than applied
        for kw in camps.values():
            kw["files"] = ["src/a.py"]
    nw("after", sid(2), "--remove", first["other"], "--by", "conductor", "--yes")
    auto_tick_after_a_key_change(bare, 2)
    assert refs(S.read_state(bare, sid(2))) == had and len(changes(bare)) == 1
    other = 3 if rule == "incomplete_prereq" else 1
    for n in (2, other):                    # in the footprints only: what decides stays the same
        kept = camps[n].get("files") or []
        camps[n]["files"] = ["src/a.py", "src/b.py"] if rule == "shared" else kept + ["src/c.py"]
    auto_tick_after_a_key_change(bare, 3)
    assert refs(S.read_state(bare, sid(2))) == had + first["added"]
    again = changes(bare)[-1]
    assert (again["edit"], again["status"]) == ("add_wait", "made") and again["id"] != first["id"]
