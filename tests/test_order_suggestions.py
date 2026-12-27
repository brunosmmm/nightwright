"""SPEC-0741: the queue order rules on hand-built facts."""
import ast
from pathlib import Path

import pytest

from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_store as ST

pytestmark = pytest.mark.fast


def camp(n, state="QUEUED", *, after=(), priority=3, idea=True, **kw):
    cid = f"C{n}"
    return {"id": cid, "state": state, "kind": "spec", "project": "P",
            "order": (priority, 1, 0, f"2026-01-{n:02d}", cid),
            "priority": priority, "created_at": f"2026-01-{n:02d}", "spec_id": f"SPEC-{n}",
            "idea": {"id": f"IDEA-{n}"} if idea else {},
            "after": [{"ref": r} for r in after], "after_removed": [], "depends_on": [],
            "diff": [], "added": [], "named": [], "text": "", "remainders": [], **kw}


def run(*camps, **facts):
    return O.compute({"campaigns": {c["id"]: c for c in camps}, "modes": {"P": "suggest"},
                      "generated": {}, **facts})


def waits(out):
    return [(r["target"], r["edit"]["add_wait"]["ref"]) for r in out["suggestions"]]


def adder(n=1, state="IMPLEMENTING", path="src/new.py", **kw):
    return camp(n, state, diff=[path], added=[path], **kw)


def part(title="Slow path estimate", ref="IDEA-50", **kw):
    return {"title": title, "ref": ref, "spec_id": None, "campaign": None, "built": False, **kw}


# ---- add_wait ---------------------------------------------------------------------------------

@pytest.mark.parametrize("state", ["IMPLEMENTING", "PARKED"])
def test_needs_a_file(state):
    out = run(adder(state=state), camp(2, named=["src/new.py"]))
    (r,) = out["suggestions"]
    assert waits(out) == [("C2", "IDEA-1")]
    assert r["rule"] == "add_wait" and r["other"] == "IDEA-1"
    assert r["never_automatic"] is (state == "PARKED")
    assert "src/new.py" in r["reason"] and not out["notices"]


@pytest.mark.parametrize("state", ["IMPLEMENTING", "PARKED", "HANDED_OFF"])
def test_shared_file(state):
    out = run(camp(1, state, diff=["a.py"]), camp(2, named=["a.py"]))
    if state == "PARKED":
        assert not out["suggestions"]
        (note,) = out["notices"]
        assert note["edit"] is None and note["target"] == "C2" and "a.py" in note["reason"]
    else:
        assert waits(out) == [("C2", "IDEA-1")] and not out["notices"]


def test_two_queued_wait_for_the_one_ahead_in_slot_order():
    out = run(camp(1, named=["a.py"]), camp(2, named=["a.py"]))
    assert waits(out) == [("C2", "IDEA-1")]
    out = run(camp(1, named=["a.py"]), camp(2, named=["a.py"], priority=1))
    assert waits(out) == [("C1", "IDEA-2")]


@pytest.mark.parametrize("other,ref", [
    ({}, "IDEA-1"), ({"idea": False}, "SPEC-1"), ({"idea": False, "spec_id": None}, "C1")])
def test_added_reference(other, ref):
    assert waits(run(adder(**other), camp(2, named=["src/new.py"]))) == [("C2", ref)]


@pytest.mark.parametrize("users", [3, 4])
def test_hub_file(users):
    camps = [camp(1, "IMPLEMENTING", diff=["hub.py"])]
    camps += [camp(n, named=["hub.py"]) for n in range(2, users + 1)]
    assert bool(run(*camps)["suggestions"]) is (users == 3)


def test_naming_the_others_new_spec_file():
    path = "docs/specs/0001-a.md"
    out = run(adder(path=path), camp(2, named=[path]))
    assert out == {"suggestions": [], "notices": []}


def test_spec_ledger_generated_and_hub_files_count_under_neither_rule():
    files = ["docs/specs/0001-a.md", "docs/LEDGER.md", "gen/out.json", "gen2/x", "hub.py"]
    a = camp(1, "IMPLEMENTING", diff=files, added=files)
    others = [camp(n, "IMPLEMENTING", diff=["hub.py"]) for n in (3, 4, 5)]
    out = run(a, camp(2, diff=files, named=files), *others,
              generated={"P": ["gen/out.json", "gen2/"]})
    assert out == {"suggestions": [], "notices": []}


def test_targets_are_queued_with_the_mode_on_in_the_same_project():
    a = adder()
    assert not run(a, camp(2, "PARKED", named=["src/new.py"]))["suggestions"]
    assert not run(a, camp(2, named=["src/new.py"], kind="merge"))["suggestions"]
    assert not run(a, camp(2, named=["src/new.py"], project="Q"))["suggestions"]
    assert not run(a, camp(2, named=["src/new.py"]), modes={"P": "off"})["suggestions"]


# ---- limits -----------------------------------------------------------------------------------

def test_no_cycle_through_depends_on():
    a = adder(depends_on=["SPEC-3"])
    out = run(a, camp(3, "IMPLEMENTING", after=["IDEA-2"]), camp(2, named=["src/new.py"]))
    assert not out["suggestions"]


def test_two_suggestions_that_would_close_a_cycle_together():
    a = camp(1, named=["b.py"], diff=["a.py"], added=["a.py"])
    b = camp(2, named=["a.py"], diff=["b.py"], added=["b.py"])
    assert waits(run(a, b)) == [("C1", "IDEA-2")]
    # a needed wait is kept before a shared one, whatever the slot order
    a = camp(1, diff=["a.py", "s.py"], added=["a.py"], named=["b.py"])
    b = camp(2, diff=["b.py", "s.py"], added=["b.py"])
    assert waits(run(a, b)) == [("C1", "IDEA-2")]


@pytest.mark.parametrize("by,suggested", [("human", False), ("conductor", True)])
def test_removed_wait(by, suggested):
    b = camp(2, named=["src/new.py"], after_removed=[{"ref": "IDEA-1", "by": by}])
    assert bool(run(adder(), b)["suggestions"]) is suggested


def test_id_is_stable_and_follows_the_deciding_facts():
    def one(named):
        a = camp(1, "IMPLEMENTING", diff=["a.py", "b.py"], added=["a.py", "b.py"])
        return run(a, camp(2, named=named, text=str(named)))["suggestions"][0]["id"]
    assert one(["a.py"]) == one(["a.py"]) != one(["a.py", "b.py"])
    assert len(one(["a.py"])) == 12 and int(one(["a.py"]), 16) >= 0


@pytest.mark.parametrize("a_ref,c_ref,suggested", [
    ("IDEA-9", "IDEA-2", False), ("C9", "C2", False),
    ("SPEC-9", "IDEA-2", True), ("IDEA-9", "SPEC-2", True)])
def test_cycle_through_another_project(a_ref, c_ref, suggested):
    c = camp(9, "IMPLEMENTING", after=[c_ref], project="Q")
    out = run(adder(after=[a_ref]), c, camp(2, named=["src/new.py"]))
    assert bool(out["suggestions"]) is suggested


# ---- idea ids of spec campaigns ---------------------------------------------------------------

def spec_adder(n=1, **kw):
    return adder(n, idea=False, aliases=["IDEA-7"], **kw)


def test_spec_campaign_answers_to_the_idea_that_names_its_spec():
    assert not run(spec_adder(after=[]), camp(2, after=["IDEA-7"], named=["src/new.py"]))[
        "suggestions"]
    a = camp(1, named=["a.py"], after=["IDEA-7"])
    b = camp(2, named=["a.py"], idea=False, aliases=["IDEA-7"])
    assert not run(a, b)["suggestions"]
    assert waits(run(spec_adder(), camp(2, named=["src/new.py"]))) == [("C2", "SPEC-1")]


@pytest.mark.parametrize("by,suggested", [("human", False), ("conductor", True)])
def test_wait_removed_by_idea_id(by, suggested):
    b = camp(2, named=["src/new.py"], after_removed=[{"ref": "IDEA-7", "by": by}])
    assert bool(run(spec_adder(), b)["suggestions"]) is suggested


def test_the_ideas_own_campaign_answers_before_one_building_its_spec():
    camps = {c["id"]: c for c in (camp(1, "MERGED"),
                                  camp(3, idea=False, aliases=["IDEA-1"]))}
    assert O.resolve(camps, "IDEA-1", "P") == "C1"


# ---- incomplete_prereq ------------------------------------------------------------------------

def prereq(*parts, state="MERGED"):
    return camp(1, state, remainders=list(parts))


@pytest.mark.parametrize("state", ["MERGED", "IMPLEMENTING"])
@pytest.mark.parametrize("text", [
    "needs IDEA-50.", "uses the  slow PATH\nestimate here",
    "## Non-goals\n\n### Later\n- x\n\n## Design\n\nIDEA-50"])
def test_named_part_with_an_idea(state, text):
    out = run(prereq(part(), state=state), camp(2, after=["IDEA-1"], text=text))
    (r,) = out["suggestions"]
    assert waits(out) == [("C2", "IDEA-50")] and r["rule"] == "incomplete_prereq"
    assert "blocks until it is queued" in r["reason"] and not r["never_automatic"]


def test_part_with_a_campaign_does_not_say_it_blocks():
    out = run(prereq(part(campaign="C3")), camp(3), camp(2, after=["IDEA-1"], text="IDEA-50"))
    (r,) = out["suggestions"]
    assert "blocks until" not in r["reason"]


@pytest.mark.parametrize("text", [
    "IDEA-500 and IDEA-50-20261227-4dbf", "## Non-goals\n\n- IDEA-50\n",
    "## Goals / Non-goals\n\n**Goals**\n- x\n\n**Non-goals**\n- IDEA-50\n",
    "## Split remainders\n\n- Slow path estimate — scope\n",
    "## Non-goals\n\n### Later\n\n- IDEA-50\n", "## Split remainders\n\n### More\n- IDEA-50\n"])
def test_unnamed_parts_get_one_notice_per_prerequisite(text):
    out = run(prereq(part(), part("Other thing", None)),
              camp(2, after=["IDEA-1"], text=text))
    assert not out["suggestions"]
    (note,) = out["notices"]
    assert note["target"] == "C2" and note["other"] == "C1"
    assert "Slow path estimate" in note["reason"] and "Other thing" in note["reason"]


def test_named_unfiled_part_only_warns():
    out = run(prereq(part(ref=None)), camp(2, after=["IDEA-1"], text="the slow path estimate"))
    assert not out["suggestions"]
    (note,) = out["notices"]
    assert "not filed" in note["reason"] and note["edit"] is None


def test_built_part_and_queued_only():
    text = "IDEA-50"
    for d in (camp(2, after=["IDEA-1"], text=text),):
        assert run(prereq(part(built=True)), d) == {"suggestions": [], "notices": []}
    d = camp(2, "IMPLEMENTING", after=["IDEA-1"], text=text)
    assert run(prereq(part()), d) == {"suggestions": [], "notices": []}


@pytest.mark.parametrize("own", [part(ref="IDEA-2"), part(spec_id="SPEC-2")])
def test_a_part_gets_no_result_about_itself(own):
    out = run(prereq(own), camp(2, after=["IDEA-1"], text="IDEA-2 Slow path estimate"))
    assert out == {"suggestions": [], "notices": []}


@pytest.mark.parametrize("d,extra", [
    (camp(2, after=["IDEA-1", "IDEA-50"]), []),
    (camp(2, after=["IDEA-1"], depends_on=["SPEC-3"]), [camp(3, "IMPLEMENTING")]),
    (camp(2, after=["IDEA-1", "IDEA-4"]), [camp(4, "IMPLEMENTING", after=["IDEA-50"])])])
def test_already_waited_part_gets_nothing(d, extra):
    d["text"] = "IDEA-50"
    p = part(spec_id="SPEC-3", campaign="C3" if d["depends_on"] else None)
    assert run(prereq(p), d, *extra) == {"suggestions": [], "notices": []}


def test_part_suggestion_makes_no_cycle():
    b = camp(3, after=["IDEA-2"])
    out = run(prereq(part(ref="IDEA-3", campaign="C3")), b,
              camp(2, after=["IDEA-1"], text="IDEA-3"))
    assert not out["suggestions"]


# ---- estimate (SPEC-0749) ---------------------------------------------------------------------

def schedule_of(seen):
    """C2 ends at 500 now, at 800 once it waits; C1 is running."""
    def schedule(priorities, waits):
        seen.append(waits)
        return {"C1": 300, "C2": 800 if waits else 500}
    return schedule


def computed(schedule, *camps):
    return O.compute({"campaigns": {c["id"]: c for c in camps}, "modes": {"P": "suggest"},
                      "generated": {}}, schedule)


def test_a_wait_has_an_estimate_and_is_not_locked():
    camps = (adder(), camp(2, named=["src/new.py"]))
    seen = []
    (r,) = computed(schedule_of(seen), *camps)["suggestions"]
    assert r["estimate"] == {"before_s": 500, "after_s": 800} and r["locked"] is False
    assert seen == [{}, {"C2": ["C1"]}]
    (r,) = computed(None, *camps)["suggestions"]
    assert r["estimate"] is None and r["locked"] is False


def test_no_estimate_for_a_ref_without_a_campaign():
    camps = (prereq(part()), camp(2, after=["IDEA-1"], text="IDEA-50"))
    (r,) = computed(schedule_of([]), *camps)["suggestions"]
    assert r["estimate"] is None


def test_no_wait_is_added_for_a_merged_campaign():
    camps = (prereq(part(campaign="C3")), camp(3, "MERGED"),
             camp(2, after=["IDEA-1"], text="IDEA-50", remainders=[]))
    camps[0]["remainders"][0]["ref"] = "IDEA-3"
    camps[2]["text"] = "IDEA-3"
    seen = []
    (r,) = computed(schedule_of(seen), *camps)["suggestions"]
    assert seen == [{}, {}] and r["estimate"] == {"before_s": 500, "after_s": 500}


# ---- the record's merge (SPEC-0751) -----------------------------------------------------------

@pytest.mark.parametrize("before,computed,after", [
    (None, True, "open"), ("open", True, "open"), ("open", False, "expired"),
    ("expired", True, "open"), ("applied", True, "open"), ("expired", False, "expired"),
    ("applied", False, "applied"), ("dismissed", True, "dismissed"),
    ("dismissed", False, "dismissed")])
def test_merge_table(before, computed, after):
    result = {"id": "r1", "edit": {"add_wait": {}}}
    old = {"status": before, "kind": "suggestion", "result": result, "first_seen": "t0",
           "changed_at": "t0", "by": "human"}
    found = {"suggestions": [result] if computed else [], "notices": []}
    entries, new = ST.merge({"r1": old} if before else {}, found, "t1")
    assert entries["r1"]["status"] == after
    assert new == ([] if before else ["r1"])
    assert entries["r1"]["changed_at"] == ("t0" if before == after else "t1")
    assert entries["r1"]["first_seen"] == ("t0" if before else "t1")


def test_merge_keeps_every_entry_and_takes_the_last_computed_result():
    entries, _new = ST.merge({}, {"suggestions": [{"id": "a", "edit": {}, "reason": "1"}],
                                  "notices": [{"id": "n", "edit": None}]}, "t0")
    assert [e["kind"] for e in entries.values()] == ["suggestion", "notice"]
    later, new = ST.merge(entries, {"suggestions": [], "notices": [
        {"id": "a", "edit": None, "reason": "2"}]}, "t1")
    assert list(later) == ["a", "n"] and not new
    assert later["a"]["kind"] == "notice" and later["a"]["result"]["reason"] == "2"
    assert later["n"]["status"] == "expired"


def test_dismissed_ids_are_left_out():
    facts = (adder(), camp(2, named=["src/new.py"]))
    (r,) = run(*facts)["suggestions"]
    assert run(*facts, dismissed={r["id"]}) == {"suggestions": [], "notices": []}
    shared = (camp(1, "PARKED", diff=["a.py"]), camp(2, named=["a.py"]))
    (note,) = run(*shared)["notices"]
    assert run(*shared, dismissed={note["id"]})["notices"] == []


def test_a_dismissed_wait_does_not_hide_another_through_the_cycle_check():
    facts = (camp(1, diff=["a.py"], added=["a.py"], named=["b.py"]),
             camp(2, diff=["b.py"], added=["b.py"], named=["a.py"]))
    first = run(*facts)
    assert waits(first) == [("C1", "IDEA-2")]
    again = run(*facts, dismissed={first["suggestions"][0]["id"]})
    assert waits(again) == [("C2", "IDEA-1")]


# ---- purity -----------------------------------------------------------------------------------

def test_ordering_does_no_io():
    tree = ast.parse(Path(O.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {f"{node.module or ''}.{a.name}" for a in node.names}
    assert imported == {"__future__.annotations", "hashlib", "json", "re", ".provenance"}
    assert not any(isinstance(n, ast.Name) and n.id in ("open", "__import__")
                   for n in ast.walk(tree))
