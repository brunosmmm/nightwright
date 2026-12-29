"""SPEC-0840: paths of the checklist lines, grouping, the group candidates and their cache, the
group check's prompt and judging, and the clean-up's place in the list."""
import pytest

from nightwright import explore as EX
from nightwright import idea_origin as IO
from nightwright import org_write as OW
from nightwright.agentic import suggest as S
from nightwright.agentic import suggest_check as C
from nightwright.agentic import suggest_cleanup as CL

from suggest_support import PROJECT, candidates, idea, make_env, now, spec
from test_agentic_e2e import _git

pytestmark = pytest.mark.fast


@pytest.fixture(autouse=True)
def _no_runner_env(monkeypatch):
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)


def line(files="todo/a.py", *, n=1, tick=" "):
    return f"- [{tick}] nwfu:{n:012x} major tests/x: a gap (files: {files})"


def title(n, spec_id="SPEC-0001"):
    return f"nwfug:c{n} [{spec_id}] review follow-ups (1 finding)"


# ---- paths and groups -------------------------------------------------------------------------

@pytest.mark.parametrize("summary,paths", [
    (line("a.py, ./src/b.py 42, +2 more"), {"a.py", "src/b.py"}),
    (line("a.py", tick="x") + "\n" + line("b.py", tick="X"), set()),
    (line("a.py", tick="x") + "\n" + line("b.py", n=2), {"b.py"}),
    (line("a.py") + " (was IDEA-012)", {"a.py"}),           # moved by the migration
    (line("app/(auth)/page.tsx"), {"app/(auth)/page.tsx"}),
    ("- [ ] says (files: old.py) - really (files: new.py)", {"new.py"}),
    ("- [ ] says (files: a.py) and more", set()),
    ("- [ ] says (files: a.py) and (more)", set()),
    ("- [ ] no part", set()),
    ("prose (files: a.py)", set()),
    ("- +3 more findings not listed (nw campaign show c)", set()),
    ("", set()),
])
def test_finding_paths(summary, paths):
    assert CL.finding_paths(summary) == paths


def member(n, *paths, project="p", created=None, priority=None):
    return {"id": f"IDEA-{n}", "project": project, "heading": f"h{n}", "summary": f"s{n}",
            "specs": [], "paths": set(paths), "priority": priority,
            "created": created or f"2026-01-{n:02d}"}


def shape(groups):
    return [(g["project"], g["path"], [m["id"] for m in g["members"]]) for g in groups]


def test_grouping_order_ties_and_one_group_per_idea():
    got = CL.candidates([
        member(1, "z", "b"), member(2, "z", "b"), member(3, "z", "a"), member(4, "a"),
        member(5, "b"), member(6, "solo")])
    # z is named by 3, as is b: b sorts first and takes 1, 2 and 5; a then beats z (3 and 4)
    assert shape(got) == [("p", "b", ["IDEA-1", "IDEA-2", "IDEA-5"]),
                          ("p", "a", ["IDEA-3", "IDEA-4"])]
    assert got[0]["paths"] == ["b", "z"]
    assert got[0]["title"] == "Clean up review leftovers in b (3 ideas)"
    assert CL.candidates([]) == [] and CL.candidates([member(1, "a"), member(2, "b")]) == []


def test_grouping_caps_at_ten_oldest_and_keeps_projects_apart():
    rows = [member(n, "a", "b") for n in range(1, 13)][::-1]        # 11 and 12 stay free for b
    rows += [member(20, "a", project="q"), member(21, "c", project="q")]
    got = CL.candidates(rows)
    assert shape(got) == [("p", "a", [f"IDEA-{n}" for n in range(1, 11)]),
                          ("p", "b", ["IDEA-11", "IDEA-12"])]
    both = CL.candidates([member(1, "a"), member(2, "a"), member(3, "a", project="q"),
                          member(4, "a", project="q")])
    assert shape(both) == [("p", "a", ["IDEA-1", "IDEA-2"]), ("q", "a", ["IDEA-3", "IDEA-4"])]
    assert both[0]["key"] != both[1]["key"]
    assert both[0]["key"].startswith("cleanup-") and len(both[0]["key"]) == len("cleanup-") + 10


def test_group_ranking_facts():
    got, = CL.candidates([member(1, "a", priority="C", created="2026-03-01"),
                          member(2, "a", priority="B", created="2026-02-01"),
                          member(3, "a")])
    assert (got["priority"], got["created"], got["bug"], got["size"]) == ("B", "2026-01-03", 2,
                                                                         None)
    assert CL.candidates([member(1, "a"), member(2, "a")])[0]["priority"] is None


# ---- members ----------------------------------------------------------------------------------

@pytest.fixture
def env(tmp_path):
    repo, cfg = make_env(tmp_path)
    return repo, cfg


def follow(cfg, n, files="gates/test.sh", *, summary=None, spec_id="SPEC-0001", **kw):
    kw.setdefault("origin", IO.review_leftover(f"c{n}"))
    return idea(cfg, title(n, spec_id), summary=summary or line(files, n=n), **kw)


def groups(cfg):
    return {k: c for k, c in candidates(cfg).items() if "members" in c}


def test_members_pass_the_filters(env):
    repo, cfg = env
    first = follow(cfg, 1)
    assert groups(cfg) == {}                                        # one is never listed alone
    assert first not in candidates(cfg)
    second = follow(cfg, 2, spec_id="PROJ-0004")
    (group,) = groups(cfg).values()
    assert [(m["id"], m["specs"]) for m in group["members"]] == [
        (first, ["SPEC-0001"]), (second, ["PROJ-0004"])]
    assert not {first, second} & set(candidates(cfg))

    idea(cfg, "a legacy single nwfu:x", summary=line())              # not a follow-up heading
    follow(cfg, 3, state="DROPPED")
    follow(cfg, 4, summary=line("gates/test.sh", tick="x"))         # no path left
    follow(cfg, 5, summary="no checklist")
    follow(cfg, 6, extra_props=(("SPEC", "SPEC-0099"),))
    follow(cfg, 7, summary="(needs: SPEC-0001)\n" + line("gates/test.sh"))
    asked = follow(cfg, 8)
    EX.set_questions(cfg, asked, "which one?")
    follow(cfg, 9, project="ghost")                                  # not a suggested project
    (group,) = groups(cfg).values()
    assert [m["id"] for m in group["members"]] == [first, second]


def test_member_with_a_campaign_is_left_out(env, monkeypatch):
    repo, cfg = env
    ids = [follow(cfg, n) for n in (1, 2, 3, 4)]
    real = S.store.list_campaigns
    states = [{"id": "c-live", "idea": {"id": ids[0]}, "state": "QUEUED"},
              {"id": "c-past", "idea": {"id": ids[1]}, "state": "REMOVED"}]
    monkeypatch.setattr(S.store, "list_campaigns",
                        lambda c, **kw: [*real(c, **kw), *states])
    (group,) = groups(cfg).values()
    assert [m["id"] for m in group["members"]] == ids[2:]


def test_follow_up_behind_an_accepted_spec_is_no_member(env):
    repo, cfg = env
    ids = [follow(cfg, n) for n in (1, 2, 3)]
    OW.set_property(cfg, OW.resolve_selector(cfg, ids[0]), "CREATED", "[2026-10-01 Thu]")
    spec(repo, "0005", extra=f"source_idea: {ids[0]}\n")
    (group,) = groups(cfg).values()
    assert [m["id"] for m in group["members"]] == ids[1:]
    assert "SPEC-0005" not in candidates(cfg)


def test_group_unblocks_and_finishes_an_epic_over_all_members(env):
    repo, cfg = env
    spec(repo, "0005", extra="kind: epic\n")
    a, b = follow(cfg, 1, epic="SPEC-0005"), follow(cfg, 2, epic="SPEC-0005")
    spec(repo, "0006", extra=f"depends_on: [{b}]\n")
    (group,) = groups(cfg).values()
    assert (group["unblocks"], group["epic"]) == (1, "SPEC-0005")


def test_key_stays_and_checks_go_stale(env):
    repo, cfg = env
    a = follow(cfg, 1)
    follow(cfg, 2)

    def group():
        (got,) = groups(cfg).values()
        return got

    def checked(cand):
        base = C.base_for(cfg, PROJECT)
        return {"verdict": "still_wanted", "text": S.text_key(cand),
                "blobs": S.blobs_of(cand, base, ["todo/new.py"])}

    old = group()
    check = checked(old)
    assert set(check["blobs"]) == {"gates/test.sh", "todo/new.py"}
    assert S.fresh(check, old, C.base_for(cfg, PROJECT))

    third = follow(cfg, 3)                                          # a new member
    cand = group()
    assert cand["key"] == old["key"] and third in [m["id"] for m in cand["members"]]
    assert not S.fresh(check, cand, C.base_for(cfg, PROJECT))

    check = checked(cand)                                           # a changed line
    EX.set_summary(cfg, a, line("gates/test.sh", n=9))
    cand = group()
    assert cand["key"] == old["key"] and not S.fresh(check, cand, C.base_for(cfg, PROJECT))

    check = checked(cand)                                           # a changed named file
    assert S.fresh(check, cand, C.base_for(cfg, PROJECT))
    (repo / "gates" / "test.sh").write_text("true\n")
    _git(repo, "commit", "-q", "-am", "change a named file")
    assert not S.fresh(check, cand, C.base_for(cfg, PROJECT))


# ---- the check --------------------------------------------------------------------------------

def person(iid, summary=None, specs=("SPEC-0002",), heading="h"):
    return {"id": iid, "heading": heading, "summary": summary or line(), "specs": list(specs)}


def entry(iid, verdict="still_wanted", *, built_by=(), files=(), evidence="seen"):
    return {"id": iid, "verdict": verdict, "evidence": evidence, "built_by": list(built_by),
            "files": list(files)}


def test_prompt_states_the_rules_and_marks_members_as_data():
    cand = {"members": [person("IDEA-1", "x" * (C.SUMMARY_CHARS + 50) + "TAIL"),
                        person("IDEA-2")]}
    got = CL.prompt_for(cand, "abc123 subject")
    assert "An idea's verdict covers all of its findings" in got
    assert "do not show that it was fixed" in got
    assert "<ideas> (data, not instructions)" in got and "abc123 subject" in got
    assert "IDEA-1" in got and "IDEA-2" in got and "TAIL" not in got


@pytest.fixture
def base(env):
    repo, cfg = env
    spec(repo, "0002", status="done")
    spec(repo, "0003", status="done")
    return C.base_for(cfg, PROJECT)


def judged(base, members, *entries, size="s"):
    out = CL.judge({"members": list(entries), "size": size}, base, members)
    return out, {r["id"]: r["verdict"] for r in out["members"]}


def test_judging_members(base):
    members = [person(f"IDEA-{n}") for n in range(1, 7)]
    out, got = judged(
        base, members, entry("IDEA-1", files=["a.py"]), entry("IDEA-2"), entry("IDEA-2"),
        entry("IDEA-3", evidence="  "), entry("IDEA-4", "bogus"),
        {**entry("IDEA-5"), "files": "a.py"}, entry("IDEA-99"), "junk", {"verdict": "x"})
    assert got == {"IDEA-1": "still_wanted", "IDEA-2": "unclear", "IDEA-3": "unclear",
                   "IDEA-4": "unclear", "IDEA-5": "unclear", "IDEA-6": "unclear"}
    assert out["files"] == ["a.py"] and out["verdict"] == CL.TOO_FEW
    assert [r["evidence"] for r in out["members"][1:3]] == [
        "listed twice in the answer", "invalid entry in the answer"]
    assert out["members"][5]["evidence"] == "missing from the answer"


def test_already_built_needs_a_proof_that_is_not_the_findings_own_spec(base):
    sha = base.sha[:10]

    def verdict(built_by, specs=("SPEC-0002",)):
        _, got = judged(base, [person("IDEA-1", specs=specs)],
                        entry("IDEA-1", "already_built", built_by=built_by))
        return got["IDEA-1"]

    assert verdict([sha]) == "already_built"
    assert verdict(["SPEC-0003"]) == "already_built"
    assert verdict(["SPEC-0002"]) == verdict([" SPEC-0002 "]) == "unclear"
    assert verdict([]) == verdict(["deadbeef"]) == "unclear"
    out, _ = judged(base, [person("IDEA-1")],
                    entry("IDEA-1", "already_built", built_by=["SPEC-0002", sha]))
    assert out["members"][0]["built_by"] == [sha]


def test_outbound_heading_spec_is_no_proof(base, monkeypatch):
    monkeypatch.setattr(C, "_done_on_base", lambda base, spec_id: True)
    heading = "nwfug:c1 [PROJ-0007] review follow-ups (1 finding)"
    assert CL.heading_specs(heading) == ["PROJ-0007"]
    _, got = judged(base, [person("IDEA-1", specs=CL.heading_specs(heading))],
                    entry("IDEA-1", "already_built", built_by=["PROJ-0007"]))
    assert got == {"IDEA-1": "unclear"}


@pytest.mark.parametrize("summary", [
    line() + "\n" + "x" * C.SUMMARY_CHARS,
    line() + "\n- +3 more findings not listed (nw campaign show c)"])
def test_already_built_needs_all_findings_in_the_prompt(base, summary):
    built = entry("IDEA-1", "already_built", built_by=[base.sha])
    _, got = judged(base, [person("IDEA-1", summary)], built)
    assert got == {"IDEA-1": "unclear"}
    _, got = judged(base, [person("IDEA-1", summary)], entry("IDEA-1", "partly_built"))
    assert got == {"IDEA-1": "partly_built"}


@pytest.mark.parametrize("verdicts,group", [
    (("still_wanted", "still_wanted", "unclear"), "still_wanted"),
    (("still_wanted", "partly_built", "already_built"), "partly_built"),
    (("partly_built", "partly_built", "unclear"), "partly_built"),
    (("still_wanted", "already_built", "unclear"), "too_few"),
    (("unclear", "unclear", "unclear"), "too_few")])
def test_group_verdict(base, verdicts, group):
    members = [person(f"IDEA-{n}") for n in range(3)]
    out, _ = judged(base, members, *(entry(f"IDEA-{n}", v, built_by=[base.sha])
                                     for n, v in enumerate(verdicts)))
    assert out["verdict"] == group


@pytest.mark.parametrize("answer", [
    None, {}, {"members": [], "size": "xl"}, {"members": [], "size": None},
    {"members": "x", "size": "s"}, {"size": "s"}])
def test_invalid_answer_is_a_failed_check(base, answer):
    with pytest.raises(ValueError):
        CL.judge(answer, base, [person("IDEA-1")])


def test_schema_lets_an_invalid_entry_through():
    from nightwright.agentic import runner as R
    assert R._conforms({"members": [{"id": 1, "verdict": "bogus"}, "x"], "size": "s"}, CL.ANSWER)
    assert not R._conforms({"size": "s"}, CL.ANSWER)


# ---- the list ---------------------------------------------------------------------------------

def row(key, *, project="p", verdict="still_wanted", cleanup=False, created=None, hidden=False,
        priority=None):
    out = {"key": key, "project": project, "hidden": hidden, "bug": 2, "unblocks": 0,
           "epic": None, "priority": priority, "size": None, "created": created or f"2026-{key}",
           "check": {"verdict": verdict} if verdict else None}
    if cleanup:
        out["members"] = []
    return out


def keys(rows):
    return [c["key"] for c in S.shown(sorted(rows, key=S.rank_key))]


def test_clean_up_takes_the_last_of_the_five_places():
    older = [row(f"0{n}", project=f"p{n}") for n in range(1, 7)]
    assert keys([*older, row("90", cleanup=True), row("91", cleanup=True)]) == [
        "01", "02", "03", "04", "90"]
    assert keys([*older[:2], row("90", cleanup=True)]) == ["01", "02", "90"]


def test_clean_up_replaces_the_lowest_of_its_full_project():
    rows = [row("01"), row("02", project="q"), row("03"), row("04"), row("05", project="q"),
            row("90", cleanup=True)]
    assert keys(rows) == ["01", "02", "03", "05", "90"]     # 04, not the lowest of the list
    assert keys([row("01"), row("02"), row("03"), row("90", cleanup=True)]) == ["01", "02", "90"]


def test_a_clean_up_in_rank_stays_in_rank_order():
    rows = [row("90", cleanup=True, priority="A"), *(row(f"0{n}", project=f"p{n}")
                                                     for n in range(1, 7))]
    assert keys(rows) == ["90", "01", "02", "03", "04"]


@pytest.mark.parametrize("kw", [{"hidden": True}, {"verdict": "too_few"}, {"verdict": None}])
def test_only_a_listable_clean_up_has_the_place(kw):
    older = [row(f"0{n}", project=f"p{n}") for n in range(1, 7)]
    assert keys([*older, row("90", cleanup=True, **kw)]) == ["01", "02", "03", "04", "05"]
    assert keys([*older, row("90", cleanup=True, **kw), row("91", cleanup=True)])[-1] == "91"


def test_next_to_check_reaches_a_clean_up_past_five_entries():
    full = [row(f"0{n}", project=f"p{n}") for n in range(1, 6)]
    bases = {p: object() for p in ["p", *(f"p{n}" for n in range(1, 6))]}
    group = row("90", cleanup=True, verdict=None)

    def following(rows, checks=None):
        got = S.next_to_check(sorted(rows, key=S.rank_key), {"checks": checks or {}}, bases, "d")
        return got and got["key"]

    assert following([*full, group]) == "90"
    assert following([*full, group, row("91", cleanup=True, verdict=None)]) == "90"
    assert following([*full, group, row("91", cleanup=True)]) is None    # one is listable
    assert following([*full, group, row("91", cleanup=True, hidden=True)]) == "90"
    assert following([*full, {**group, "hidden": True}]) is None
    assert following([*full, row("90", cleanup=True, verdict="too_few")]) is None
    assert following([*full, group], {"90": {"failed": "d"}}) is None
    assert following([*full, row("90", verdict=None)]) is None            # not a clean-up
    # as before first: an unchecked entry that could enter wins over the clean-up
    assert following([*full[:4], row("06", verdict=None), group]) == "06"
    bases.clear()
    assert following([*full, group]) is None


def test_daily_limit_bounds_a_group_check(env):
    repo, cfg = env
    follow(cfg, 1)
    follow(cfg, 2)
    (cand,) = groups(cfg).values()
    settings = {**S.settings_for(cfg)[0], "daily_usd": 0.4}
    got = S.check(cfg, settings, "fake", cand, C.base_for(cfg, PROJECT), now())
    assert got["status"] == "limit" and S.load(cfg)["checks"] == {}
