"""SPEC-0759: footprints, the wait graph and `drop_wait` on hand-built facts, the split parts a
wait includes, and the 2026-12-25 replay."""
import json
from pathlib import Path

import pytest

from nightwright import org_write as OW
from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_facts as F
from nightwright.agentic import ordering_store as ST
from nightwright.agentic import split_parts as SPL

from test_agentic_e2e import make_cfg

pytestmark = pytest.mark.fast

AUTO = {"by": "conductor"}


def camp(n, state="QUEUED", *, after=(), files=None, waits=None, by=AUTO, **kw):
    cid = f"C{n}"
    entries = [{"ref": r, "kind": "idea" if r.startswith("IDEA-") else "campaign", **by}
               for r in after]
    return {"id": cid, "state": state, "kind": "spec", "project": "P",
            "order": (3, 1, 0, f"2026-01-{n:02d}", cid), "priority": 3,
            "created_at": f"2026-01-{n:02d}", "spec_id": f"SPEC-{n}",
            "idea": {"id": f"IDEA-{n}"}, "after": entries, "after_removed": [],
            "depends_on": [], "diff": [], "added": [], "named": [], "text": "", "remainders": [],
            "scout_files": [f"src/{n}.py"] if files is None else files,
            "waits": {r: [r] for r in after} if waits is None else waits, **kw}


def facts(*camps, yes=(), **kw):
    """Every pair has the verdict `no` but the `(waiting, waited on)` numbers in `yes`."""
    needs = {a["id"]: {b["id"]: "no" for b in camps if b is not a} for a in camps}
    for x, y in yes:
        needs[f"C{x}"][f"C{y}"] = "yes"
    return {"campaigns": {c["id"]: c for c in camps}, "modes": {"P": "suggest"},
            "generated": {}, "needs": needs, **kw}


def removals(f, schedule=None):
    return [r for r in O.compute(f, schedule)["suggestions"] if r["rule"] == "drop_wait"]


def edits(f):
    return [(r["target"], r["edit"]["drop_wait"]["ref"], r["edit"]["drop_wait"]["add"])
            for r in removals(f)]


def part(title="Slow path estimate", ref="IDEA-50", **kw):
    return {"title": title, "ref": ref, "spec_id": None, "campaign": None, "built": False, **kw}


def chain(*, yes=(), **third):
    """C2 after IDEA-1, C3 after IDEA-2."""
    return facts(camp(1), camp(2, after=["IDEA-1"]), camp(3, after=["IDEA-2"], **third), yes=yes)


# ---- footprint and hub files ------------------------------------------------------------------

UNION = {"a", "b", "c"}


@pytest.mark.parametrize("state,resume,keys,files,known", [
    ("QUEUED", None, {"diff": ["docs/specs/x.md", "docs/LEDGER.md"]}, set(), False),
    ("IMPLEMENTING", None, {"diff": ["a"]}, {"a"}, False),
    ("QUEUED", None, {}, set(), False),
    ("QUEUED", None, {"diff": ["a"], "named": ["b"], "scout_files": ["c"]}, UNION, True),
    ("IMPLEMENTING", None, {"diff": ["a"], "scout_files": ["c"]}, {"a", "c"}, True),
    ("QUEUED", None, {"named": ["b"]}, {"b"}, True),
    *[(s, None, {"diff": ["a"], "named": ["b"], "scout_files": ["c"]}, {"a"}, True)
      for s in O.BUILT],
    ("GATING", None, {"scout_files": ["c"]}, set(), False),
    ("WAITING", "GATING", {"diff": ["a"], "scout_files": ["c"]}, {"a"}, True),
    ("WAITING", "IMPLEMENTING", {"diff": ["a"], "scout_files": ["c"]}, {"a", "c"}, True),
    ("PARKED", "REVIEWING", {"diff": ["a"], "scout_files": ["c"]}, {"a"}, True),
    ("PARKED", "IMPLEMENTING", {"diff": ["a"]}, {"a"}, False),
])
def test_footprint(state, resume, keys, files, known):
    entry = camp(1, state, files=[], resume_to=resume)
    entry.update(keys)
    assert O.footprint(entry, O._files(facts(entry))["C1"]) == (files, known)


def test_hub_and_regenerated_files_are_in_no_footprint():
    camps = [camp(1, files=["hub", "gen/x", "one"], diff=["docs/specs/a.md"]),
             camp(2, files=[], diff=["hub"]), camp(3, files=[], named=["hub"]),
             camp(4, files=["hub"])]
    f = facts(*camps, generated={"P": ["gen/"]})
    files = O._files(f)
    assert O.footprint(camps[0], files["C1"]) == ({"one"}, True)
    assert O.footprint(camps[3], files["C4"]) == (set(), False)
    three = facts(*camps[:3])
    assert "hub" in O.footprint(camps[0], O._files(three)["C1"])[0]


@pytest.mark.parametrize("other", [{"files": ["a"]}, {"files": [], "diff": ["a"]}])
def test_the_shared_file_rule_uses_the_footprint(other):
    out = O.compute(facts(camp(1, "IMPLEMENTING", **other), camp(2, files=["a"])))
    (r,) = out["suggestions"]
    assert (r["rule"], r["target"], r["edit"]["add_wait"]["ref"]) == ("add_wait", "C2", "IDEA-1")


def test_a_built_campaign_shares_its_diff_only():
    out = O.compute(facts(camp(1, "GATING", files=["a"], diff=["b"]), camp(2, files=["a"])))
    assert out["suggestions"] == [] and out["notices"] == []


# ---- drop_wait --------------------------------------------------------------------------------

def test_a_wait_nothing_needs_is_removed():
    (r,) = removals(facts(camp(1), camp(2, after=["IDEA-1"])))
    assert (r["rule"], r["target"], r["other"]) == ("drop_wait", "C2", "IDEA-1")
    assert r["edit"] == {"drop_wait": {"campaign": "C2", "ref": "IDEA-1", "add": []}}
    assert r["locked"] is False and r["never_automatic"] is False and r["estimate"] is None
    assert "IDEA-1" in r["reason"] and "waits for nothing" in r["reason"]


def _verdict(value):
    def change(f):
        f["needs"]["C2"]["C1"] = value
        if value is None:
            del f["needs"]["C2"]["C1"]
    return change


def _on(cid, **keys):
    return lambda f: f["campaigns"][cid].update(keys)


@pytest.mark.parametrize("change", [
    _verdict("yes"), _verdict("unsure"), _verdict(None),
    _on("C1", scout_files=None), _on("C2", scout_files=None), _on("C1", scout_files=["src/2.py"]),
    _on("C1", project="Q"), _on("C2", depends_on=["SPEC-1"]), _on("C2", kind="revert"),
    _on("C2", state="IMPLEMENTING"), _on("C2", waits={"IDEA-1": []}),
    _on("C2", waits={"IDEA-1": ["IDEA-99"]}), _on("C2", text="It builds on IDEA-99."),
    lambda f: f["modes"].update(P="off"),
])
def test_reasons_to_keep_a_wait(change):
    f = facts(camp(1), camp(2, after=["IDEA-1"]))
    change(f)
    if f["campaigns"]["C2"]["text"]:
        f["campaigns"]["C1"]["idea"] = {"id": "IDEA-99"}
        f["campaigns"]["C2"]["after"] = [{"ref": "C1", "kind": "campaign", **AUTO}]
        f["campaigns"]["C2"]["waits"] = {"C1": ["C1"]}
    assert removals(f) == []


def test_a_pair_lost_downstream_of_the_target_counts():
    assert edits(chain()) == [("C2", "IDEA-1", []), ("C3", "IDEA-2", [])]
    # C3 needs C1: C2 keeps its wait on it, and C3 takes it over when it drops C2
    assert edits(chain(yes=[(3, 1)])) == [("C3", "IDEA-2", ["C1"])]


@pytest.mark.parametrize("who,removed", [("human", True), ("conductor", False)])
def test_a_wait_a_person_removed_is_never_added(who, removed):
    f = chain(yes=[(3, 1)], after_removed=[{"ref": "IDEA-1", "by": who}])
    found = [e for e in edits(f) if e[0] == "C3"]
    assert found == ([] if removed else [("C3", "IDEA-2", ["C1"])])


def test_an_addition_another_one_implies_is_left_out():
    f = facts(camp(1), camp(2, after=["IDEA-1"]), camp(3, after=["IDEA-2"]),
              camp(4, after=["IDEA-3"]), yes=[(4, 1), (4, 2)])
    assert ("C4", "IDEA-3", ["C2"]) in edits(f)


def test_a_wait_another_entry_gives_loses_nothing():
    f = facts(camp(1), camp(2, after=["IDEA-1"]), camp(3, after=["IDEA-2", "IDEA-1"]))
    assert [e for e in edits(f) if e[:2] == ("C3", "IDEA-1")] == []


def test_wait_graph_has_unmet_waits_only():
    f = facts(camp(1, "MERGED"), camp(2, depends_on=["SPEC-1"]),
              camp(3, after=["IDEA-1"], waits={"IDEA-1": []}),
              camp(4, after=["IDEA-2"], kind="merge"),
              camp(5, after=["IDEA-2"], waits={"IDEA-2": ["IDEA-2", "IDEA-77", "IDEA-5"]}))
    assert O.wait_graph(f["campaigns"]) == {
        "C1": set(), "C2": set(), "C3": set(), "C4": set(), "C5": {"C2", "ref:IDEA-77"}}


def test_split_parts_are_compared_and_asked():
    def with_part(*extra):
        return facts(camp(1), camp(2, after=["IDEA-1"], waits={"IDEA-1": ["IDEA-1", "IDEA-50"]}),
                     *extra)

    assert removals(with_part()) == []                      # the part is not queued
    queued = camp(5, idea={"id": "IDEA-50"})
    assert edits(with_part(queued)) == [("C2", "IDEA-1", [])]
    assert ("C2", "C5") in O.wanted(with_part(queued))["pairs"]
    queued["scout_files"] = ["src/2.py"]
    assert removals(with_part(queued)) == []


def test_an_unfiled_part_of_an_unmerged_prerequisite_keeps_the_wait():
    one = camp(1, remainders=[part(ref=None)])
    assert removals(facts(one, camp(2, after=["IDEA-1"]))) == []
    f = facts(one, camp(2, after=["IDEA-1"]), camp(3, after=["IDEA-2"]))
    assert removals(f) == []
    one["remainders"] = [part()]
    assert edits(f) == [("C2", "IDEA-1", []), ("C3", "IDEA-2", [])]


@pytest.mark.parametrize("text", ["It needs IDEA-1.", "Follows the Slow path estimate."])
def test_a_text_that_asks_for_the_wait_keeps_it(text):
    f = facts(camp(1), camp(2, after=["C1"], text=text),
              camp(3, "MERGED", remainders=[part(ref="IDEA-1", campaign="C1")]))
    assert removals(f) == []
    f["campaigns"]["C2"]["text"] = "## Non-goals\n\n" + text
    assert edits(f) == [("C2", "C1", [])]


@pytest.mark.parametrize("by,locked", [
    ({"by": "human"}, True), ({"by": "conductor", "for_human": True}, True), ({}, True),
    (AUTO, False)])
def test_a_wait_a_person_set_is_locked(by, locked):
    (r,) = removals(facts(camp(1), camp(2, after=["IDEA-1"], by=by)))
    assert r["locked"] is locked


def test_ids_are_stable_and_dismissible():
    (r,) = removals(facts(camp(1), camp(2, after=["IDEA-1"])))
    more = facts(camp(1), camp(2, after=["IDEA-1"], files=["other"]), camp(3, after=["IDEA-2"]))
    assert r["id"] in [x["id"] for x in removals(more)]
    more["dismissed"] = [r["id"]]
    assert [x["target"] for x in removals(more)] == ["C3"]


def test_nothing_is_suggested_back_after_a_removal():
    f = facts(camp(1), camp(2, after=["IDEA-1"]))
    (r,) = removals(f)
    after = O.with_edit(f, r["edit"], {"by": "human"})
    assert after["campaigns"]["C2"]["after"] == [] and f["campaigns"]["C2"]["after"]
    assert after["campaigns"]["C2"]["after_removed"] == [{"ref": "IDEA-1", "by": "human"}]
    assert O.compute(after) == {"suggestions": [], "notices": []}


def test_with_edit_adds_the_waits():
    f = chain(yes=[(3, 1)])
    (r,) = removals(f)
    three = O.with_edit(f, r["edit"], AUTO)["campaigns"]["C3"]
    assert three["after"] == [{"ref": "C1", "kind": "campaign", **AUTO}]
    assert three["waits"] == {"C1": ["C1"]}
    added = O.with_edit(f, {"add_wait": {"campaign": "C1", "ref": "IDEA-3"}}, AUTO)
    assert added["campaigns"]["C1"]["waits"] == {"IDEA-3": ["IDEA-3"]}


def split_one(**five):
    """C1 (IDEA-1) is split into IDEA-50 (C5, itself split into IDEA-52), the built IDEA-51 and
    SPEC-60."""
    one = camp(1, remainders=[part(campaign="C5"), part("Done", "IDEA-51", built=True)],
               spec_parts=[{"ref": "SPEC-60", "built": False}])
    five = camp(5, idea={"id": "IDEA-50"}, remainders=[part("Deeper", "IDEA-52")], **five)
    return facts(one, camp(3), five)


@pytest.mark.parametrize("waiter,five,waited", [
    ("C3", {}, ["IDEA-1", "IDEA-50", "SPEC-60", "IDEA-52"]),
    ("C5", {}, ["IDEA-1"]),                                 # a part of the split
    ("C3", {"after": ["C3"]}, ["IDEA-1", "SPEC-60", "IDEA-52"]),    # IDEA-50 waits for C3
])
def test_with_edit_adds_a_split_ideas_parts(waiter, five, waited):
    f = split_one(**five)
    out = O.with_edit(f, {"add_wait": {"campaign": waiter, "ref": "IDEA-1"}}, AUTO)
    assert out["campaigns"][waiter]["waits"]["IDEA-1"] == waited


def test_a_dry_run_computes_a_removal_again_after_an_added_wait(monkeypatch):
    # C3 names a file C2 adds and needs C1; C5, a split part of C2, waits after C1
    new = {"diff": ["src/new.py"], "added": ["src/new.py"]}
    f = facts(camp(1), camp(2, remainders=[part(campaign="C5")], **new),
              camp(3, named=["src/new.py"]), camp(5, idea={"id": "IDEA-50"}, after=["IDEA-1"]),
              yes=[(3, 1)])
    found = O.compute(f)
    add, removal = found["suggestions"]
    assert (add["rule"], add["target"], removal["target"]) == ("add_wait", "C3", "C5")
    monkeypatch.setattr(ST, "_apply_one", lambda *a, **k: None)
    given = {"project": None, "write": False, "by": "conductor", "why": None, "for_human": False}
    items = ST._apply_found(None, {"entries": {}}, f, found, [], **given)
    assert [i["status"] for i in items] == ["would apply", "skipped"]
    assert items[1]["reason"] == "no longer safe after an earlier edit"


def test_a_met_dependency_gives_no_edge_and_is_still_no_candidate():
    one = camp(1, depends_on=["SPEC-77"], dep_waits=[])
    two = camp(2, after=["IDEA-1"], depends_on=["SPEC-88"], dep_waits=[])
    (r,) = removals(facts(one, two))
    assert "waits for nothing" in r["reason"] and "SPEC-88" not in r["reason"]
    one["dep_waits"] = ["SPEC-77"]
    assert removals(facts(one, two)) == []
    one["dep_waits"] = []
    two["depends_on"] = ["SPEC-1"]                          # named by the spec, though met
    assert removals(facts(one, two)) == []


def test_two_removals_safe_alone_and_not_together():
    f = facts(camp(1), camp(2, after=["IDEA-1"]), camp(3, after=["IDEA-1"]),
              camp(4, after=["IDEA-2", "IDEA-3"]), yes=[(4, 1), (2, 1), (3, 1)])
    first, second = removals(f)
    assert [first["other"], second["other"]] == ["IDEA-2", "IDEA-3"]
    again = removals(O.with_edit(f, first["edit"], AUTO))
    assert second["id"] not in [r["id"] for r in again]
    assert [r["edit"]["drop_wait"]["add"] for r in again] == [["C1"]]


@pytest.mark.parametrize("took,estimate", [
    ((60, 60), {"before_s": 120, "after_s": 60}), (None, None)])
def test_estimate(took, estimate):
    jobs = [{"st": {"id": f"C{n}", "state": "QUEUED", "created_at": f"2026-01-0{n}"},
             "after": {"C1"} if n == 2 else set(), "take": "queued", "took": took, "floor": None}
            for n in (1, 2)]
    (r,) = removals(facts(camp(1), camp(2, after=["IDEA-1"])), F._schedule(jobs, 2))
    assert r["estimate"] == estimate


def test_dismissed_and_applied_removals_are_merged_like_other_results():
    f = facts(camp(1), camp(2, after=["IDEA-1"]))
    entries, new = ST.merge({}, O.compute(f), "t")
    assert new == [removals(f)[0]["id"]] and entries[new[0]]["result"]["rule"] == "drop_wait"


# ---- the 2026-12-25 replay --------------------------------------------------------------------

def test_replay_of_2026_12_25():
    doc = json.loads((Path(__file__).parent / "fixtures" / "order_20261225.json").read_text())
    by_idea = {c["idea"]: f"C{c['n']}" for c in doc["campaigns"]}
    camps = [camp(c["n"], files=c["files"], after=c["after"], idea={"id": c["idea"]})
             for c in doc["campaigns"]]
    f = facts(*camps)
    for waiting, on in doc["needs"]:
        f["needs"][by_idea[waiting]][by_idea[on]] = "yes"

    def ends(f):
        graph = O.wait_graph(f["campaigns"])
        jobs = [{"st": {"id": cid, "state": "QUEUED", "created_at": e["created_at"]},
                 "after": graph[cid], "take": "queued",
                 "took": (doc["duration_s"],) * 2, "floor": None}
                for cid, e in f["campaigns"].items()]
        return F._schedule(jobs, doc["slots"])

    first, second = removals(f, ends(f))
    assert [(r["target"], r["other"]) for r in (first, second)] == [
        (by_idea["IDEA-1628"], "IDEA-1627"), (by_idea["IDEA-1606"], "IDEA-1629")]
    for result in (first, second):
        f = O.with_edit(f, result["edit"], AUTO)
    assert {e["idea"]["id"]: [[a["kind"], a["ref"]] for a in e["after"]]
            for e in f["campaigns"].values()} == {
        idea: [[kind, by_idea[ref] if kind == "campaign" else ref] for kind, ref in rows]
        for idea, rows in doc["expected"].items()}
    assert removals(f) == []
    done = ends(f)({}, {})
    early, late = ([done[by_idea[i]] for i in pair] for pair in doc["together"])
    assert early == [doc["duration_s"]] * 2 and late == [doc["duration_s"] * 2] * 2


# ---- the split parts a wait includes ----------------------------------------------------------

@pytest.fixture
def split(tmp_path):
    """IDEA top (SPEC-0001) split into `free` and `loops`; `loops` waits after `waiter`."""
    repo = tmp_path / "repo"
    (repo / "docs" / "specs").mkdir(parents=True)
    cfg = make_cfg(tmp_path, repo, tmp_path / "script.json")

    def idea(title, **props):
        return OW.add_idea(cfg, title, extra_props=tuple(props.items()))[2]

    waiter = idea("waiter")
    top = idea("top", SPEC="SPEC-0001")
    free, loops = idea("free"), idea("loops", AFTER=waiter)
    body = ("## Split remainders\n\n"
            f"- {free} — Free part — scope\n- {loops} — Looping part — scope\n")

    def spec(status):
        (repo / "docs" / "specs" / "0001-top.md").write_text(
            f"---\nid: SPEC-0001\ntitle: top\nstatus: {status}\n---\n\n{body}")

    def waited(who, merged):
        spec("done" if merged else "accepted")
        state = {"id": f"c-{who}", "repo": {"root": str(repo)}, "idea": {"id": who}}
        lines = None if merged else ("SPEC-0001", body, {})
        return SPL.waited(cfg, state, {"ref": top, "kind": "idea"},
                          lambda _at, _kind, ref: lines if ref == top else None)

    return waited, waiter, top, free, loops


@pytest.mark.parametrize("merged", [False, True])
def test_waited_follows_the_real_waits_exclusions(split, merged):
    waited, waiter, top, free, loops = split
    own = [] if merged else [top]
    assert waited("IDEA-999", merged) == own + [free, loops]
    assert waited(waiter, merged) == own + [free]           # `loops` waits for the waiter
    assert waited(free, merged) == own                      # a part of the split itself
