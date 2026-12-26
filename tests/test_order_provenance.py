"""SPEC-0669: who set each `after` wait and priority, why, and what an automatic writer may not
change. Uses the SPEC-0176 end-to-end harness (temp repo + temp org)."""
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright import org_write as OW
from nightwright.agentic import provenance as PV
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.cli import cli

from test_agentic_e2e import make_cfg, make_repo, script

pytestmark = pytest.mark.fast

SKILLS = Path(__file__).resolve().parents[1] / "skills"


@pytest.fixture
def env(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    ideas = [OW.add_idea(cfg, f"idea {n}")[2] for n in "abcd"]
    return cfg, ideas


def nw(*args):
    r = CliRunner().invoke(cli, ["queue", *args])
    assert r.exit_code == 0, r.output
    return r.output


def campaign(cfg, idea):
    (st,) = [s for s in S.list_campaigns(cfg) if Q._idea_id_of(s) == idea]
    return st


def queue(cfg, idea, *args):
    nw("add", idea, *args, "--yes")
    return campaign(cfg, idea)


def entry(st, ref):
    (e,) = [e for e in Q.after_entries(st) if e["ref"] == ref]
    return e


def who(rec):
    return rec["by"], rec["why"], rec["for_human"]


def notes(cfg, cid):
    return [e["text"] for e in S.read_ledger(cfg, cid, types=["note"])]


def test_add_records_waits_and_given_priority(env):
    cfg, (a, b, _, _) = env
    queue(cfg, a)
    st = queue(cfg, b, "--after", a, "--priority", "3", "--by", "conductor",
               "--why", "shared file", "--for-human")
    e = entry(st, a)
    assert who(e) == ("conductor", "shared file", True) and e["source"] == "option" and e["at"]
    assert who(st["priority_set"]) == ("conductor", "shared file", True)
    assert st["priority_set"]["at"]


def test_add_without_priority_stores_null_and_is_unlocked(env):
    cfg, (a, _, _, _) = env
    st = queue(cfg, a)
    assert "priority_set" in st and st["priority_set"] is None
    assert not PV.priority_locked(st) and "after" not in st


def test_batch_add_records_provenance(env):
    cfg, (a, b, c, _) = env
    queue(cfg, a)
    nw("add", b, c, "--after", a, "--priority", "2", "--by", "conductor", "--why", "w",
       "--for-human", "--yes")
    for idea in (b, c):
        st = campaign(cfg, idea)
        assert who(entry(st, a)) == ("conductor", "w", True)
        assert who(st["priority_set"]) == ("conductor", "w", True)


def test_batch_add_without_priority(env):
    cfg, (a, b, _, _) = env
    nw("add", a, b, "--yes")
    assert campaign(cfg, a)["priority_set"] is None and campaign(cfg, b)["priority_set"] is None


@pytest.mark.parametrize("batch", [False, True])
def test_idea_after_is_locked_when_an_agent_queues_it(env, batch):
    cfg, (a, b, c, d) = env
    OW.set_property(cfg, OW.resolve_selector(cfg, b), "AFTER", f"{a} {c}")
    queue(cfg, a)
    queue(cfg, c)
    args = ["add", b, *([d] if batch else []), "--after", c, "--after", a if batch else c,
            "--by", "conductor", "--why", "mine", "--yes"]
    nw(*args)
    st = campaign(cfg, b)
    given, derived = entry(st, c), entry(st, a)
    assert given["source"] == derived["source"] == "idea_after"    # given both ways for `c`
    assert PV.locked(given) and PV.locked(derived)
    assert given["why"] == "mine"
    assert derived["why"] == ("mine" if batch else None)          # `:AFTER:` only: no why


def test_merge_priority(env, tmp_path):
    cfg, _ = env
    from test_agentic_queue_merge import branch_wt
    repo = Path(Q.P.project_config(cfg, "Meta-Tools")["_root"])
    branch_wt(tmp_path, repo, "fix/one")
    branch_wt(tmp_path, repo, "fix/two")
    nw("merge", "fix/one", "--project", "Meta-Tools", "--yes")
    nw("merge", "fix/two", "--project", "Meta-Tools", "--priority", "2", "--by", "steward:Meta-Tools",
       "--why", "asked", "--for-human", "--yes")
    by_branch = {s["merge"]["branch"]: s for s in S.list_campaigns(cfg)}
    assert by_branch["fix/one"]["priority_set"] is None
    assert who(by_branch["fix/two"]["priority_set"]) == ("steward:Meta-Tools", "asked", True)


def test_after_edit_keeps_others_records_removal_and_readd_deletes_it(env):
    cfg, (a, b, c, d) = env
    queue(cfg, a)
    queue(cfg, c)
    cid = queue(cfg, b, "--after", a, "--why", "first")["id"]
    first = entry(S.read_state(cfg, cid), a)
    nw("after", cid, "--add", c, "--by", "conductor", "--why", "second", "--yes")
    st = S.read_state(cfg, cid)
    assert entry(st, a) == first and who(entry(st, c)) == ("conductor", "second", False)

    nw("after", cid, "--remove", a, "--why", "not needed", "--for-human", "--by", "conductor",
       "--yes")
    st = S.read_state(cfg, cid)
    (gone,) = st["after_removed"]
    assert gone["ref"] == a and who(gone) == ("conductor", "not needed", True) and gone["at"]
    assert [e["ref"] for e in Q.after_entries(st)] == [c]
    assert notes(cfg, cid)[-1] == f"after: {c} (idea) by conductor: not needed"

    nw("after", cid, "--add", a, "--yes")
    st = S.read_state(cfg, cid)
    assert "after_removed" not in st and who(entry(st, a)) == ("human", None, False)


def test_unlocked_repeat_keeps_a_locked_wait(env):
    cfg, (a, b, _, _) = env
    queue(cfg, a)
    cid = queue(cfg, b, "--after", a, "--why", "mine")["id"]
    before = entry(S.read_state(cfg, cid), a)
    nw("after", cid, "--add", a, "--by", "conductor", "--why", "agent", "--yes")
    assert entry(S.read_state(cfg, cid), a) == before
    nw("after", cid, "--add", a, "--by", "conductor", "--why", "relayed", "--for-human", "--yes")
    assert who(entry(S.read_state(cfg, cid), a)) == ("conductor", "relayed", True)


def test_locked_repeat_keeps_idea_after_source(env):
    cfg, (a, b, _, _) = env
    OW.set_property(cfg, OW.resolve_selector(cfg, b), "AFTER", a)
    queue(cfg, a)
    cid = queue(cfg, b, "--by", "conductor")["id"]
    nw("after", cid, "--add", a, "--yes")
    e = entry(S.read_state(cfg, cid), a)
    assert e["source"] == "idea_after" and e["by"] == "human"


def test_prioritize_and_repeat(env):
    cfg, (a, _, _, _) = env
    cid = queue(cfg, a)["id"]
    nw("prioritize", cid, "1", "--why", "urgent", "--yes")
    st = S.read_state(cfg, cid)
    assert st["priority"] == 1 and who(st["priority_set"]) == ("human", "urgent", False)
    assert notes(cfg, cid)[-1] == "priority: 3 → 1 by human: urgent"

    nw("prioritize", cid, "1", "--by", "conductor", "--yes")       # an unlocked repeat
    assert S.read_state(cfg, cid)["priority_set"] == st["priority_set"]
    nw("prioritize", cid, "2", "--by", "conductor", "--yes")       # a different value replaces
    st = S.read_state(cfg, cid)
    assert who(st["priority_set"]) == ("conductor", None, False) and not PV.priority_locked(st)
    nw("prioritize", cid, "2", "--by", "conductor", "--for-human", "--yes")
    assert PV.priority_locked(S.read_state(cfg, cid))


@pytest.mark.parametrize("parent", [
    {"priority": 1, "priority_set": {"by": "human", "at": "t", "why": "w", "for_human": False}},
    {"priority": 3, "priority_set": None},
    {"priority": 1},                                   # queued before SPEC-0669
])
def test_split_child_takes_the_parents_priority_provenance(env, monkeypatch, parent):
    cfg, (a, _, _, _) = env
    seen = {}

    def fake_plan(cfg_, ids, **kw):
        seen.update(kw)
        return {"items": []}

    with monkeypatch.context() as m:
        m.setattr(Q, "plan_add_batch", fake_plan)
        m.setattr(Q, "apply_add_batch", lambda *a, **k: None)
        Q._queue_split_children(cfg, {"kind": "split", "split": {"parts": []},
                                      "project": "Meta-Tools", **parent}, [])
    batch = Q.plan_add_batch(cfg, [a], priority=seen["priority"],
                             priority_from=seen["priority_from"])
    Q.apply_add_batch(cfg, batch, by="queue")
    st = campaign(cfg, a)
    assert st["priority"] == parent["priority"]
    assert ("priority_set" in st) == ("priority_set" in parent)
    assert st.get("priority_set") == parent.get("priority_set")
    assert PV.priority_locked(st) == (parent["priority"] == 1)


@pytest.mark.parametrize("rec,locked", [
    ({"by": "human"}, True),
    ({"by": "conductor", "for_human": True}, True),
    ({"by": "conductor", "source": "idea_after"}, True),
    ({"ref": "IDEA-1", "kind": "idea"}, True),                     # written before this spec
    ({"by": "conductor", "for_human": False, "source": "option"}, False),
    ({"by": "steward:X"}, False),
    ({"by": "queue"}, False),
])
def test_locked(rec, locked):
    assert PV.locked(rec) is locked


@pytest.mark.parametrize("state,locked", [
    ({"priority_set": None, "priority": 1}, False),
    ({"priority_set": {"by": "human"}, "priority": 3}, True),
    ({"priority_set": {"by": "conductor"}, "priority": 1}, False),
    ({"priority": 1}, True),
    ({"priority": 3}, False),
    ({}, False),
])
def test_priority_locked(state, locked):
    assert PV.priority_locked(state) is locked
    assert PV.edit_locked(state, None, "priority") is locked


def test_edit_locked_waits():
    person, agent = {"by": "human"}, {"by": "conductor"}
    other = {"id": "C-2", "spec_id": "SPEC-0002", "idea": {"id": "IDEA-2"}}
    me = {"id": "C-1", "spec_id": "SPEC-0001"}
    for ref in ("C-2", "SPEC-0002", "IDEA-2"):
        assert PV.edit_locked({**me, "after": [{"ref": ref, **person}]}, other, "remove_wait")
        assert not PV.edit_locked({**me, "after": [{"ref": ref, **agent}]}, other, "remove_wait")
        removed = {**me, "after_removed": [{"ref": ref, **person}]}
        assert PV.edit_locked(removed, other, "add_wait")
        assert PV.edit_locked(other, removed, "add_wait")          # re-added the other way round
        assert not PV.edit_locked({**me, "after_removed": [{"ref": ref, **agent}]}, other,
                                  "add_wait")
    assert PV.edit_locked({**me, "after": ["IDEA-2"]}, other, "remove_wait")       # legacy
    assert PV.edit_locked({**me, "after_removed": [{"ref": "IDEA-9", **person}]}, "IDEA-9",
                          "add_wait")                              # no campaign for it
    assert not PV.edit_locked(me, other, "add_wait")
    with pytest.raises(ValueError):
        PV.edit_locked(me, other, "reorder")


def test_backlog_json_shows_provenance(env):
    cfg, (a, b, c, _) = env
    queue(cfg, a)
    queue(cfg, c)
    cid = queue(cfg, b, "--after", a, "--after", c, "--priority", "2", "--why", "w")["id"]
    nw("after", cid, "--remove", c, "--by", "conductor", "--yes")
    rows = {r["campaign"]: r for r in json.loads(nw("backlog", "--json"))["items"]}
    row = rows[cid]
    assert row["after"] == [a] and row["priority"] == 2
    assert who(row["priority_set"]) == ("human", "w", False)
    assert [(e["ref"], e["by"], e["why"]) for e in row["after_set"]] == [(a, "human", "w")]
    assert [(r["ref"], r["by"]) for r in row["after_removed"]] == [(c, "conductor")]
    bare = rows[campaign(cfg, a)["id"]]
    assert bare["priority_set"] is None and bare["after_set"] == bare["after_removed"] == []


def test_old_and_new_state_order_and_wait_alike(env):
    cfg, (a, b, _, _) = env
    queue(cfg, a)
    new = queue(cfg, b, "--after", a, "--priority", "2")
    old = {k: v for k, v in new.items() if k != "priority_set"}
    old["after"] = [{"ref": a, "kind": "idea"}]
    assert Q.admission_key(old) == Q.admission_key(new)
    assert Q.after_met(cfg, old, Q.after_entries(old)[0]) == \
        Q.after_met(cfg, new, Q.after_entries(new)[0])


@pytest.mark.parametrize("name", ["nw-conduct", "nw-steward"])
def test_skills_name_the_relay_options(name):
    text = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
    assert "--for-human" in text and "--why" in text
