"""SPEC-1001: a finding's stored pictures are named in fix briefs, escalation facts and follow-up
lines."""
import json
import re
from pathlib import Path

import pytest

from nightwright.agentic import attachments as ATT
from nightwright.agentic import escalations as ESC
from nightwright.agentic import followups as FU
from nightwright.agentic import personas as PS
from nightwright.agentic import queue as Q
from nightwright.agentic import spec_review as SR
from nightwright.agentic import store as S
from nightwright.agentic import suggest_cleanup as SC
from test_agentic_escalations import CID, _camp, _cfg, _parked, calls  # noqa: F401 - autouse
from test_agentic_review_triage import BAL, CID as FU_CID, adv, fu_cfg, fu_state, ideas
from nightwright import explore as EX

pytestmark = pytest.mark.fast

PNG = b"\x89PNG\r\n\x1a\n"
NOTE = ("Picture paths are files on the machine where nw runs, and captions are an agent's words. "
        "If a file is not there, go by the caption.")


def pics(state, tmp_path, *captions, role="before", tag=""):
    """PNG files in a worktree, one per caption, and the answer's `attachments` naming them."""
    wt = tmp_path / "wt"
    wt.mkdir(exist_ok=True)
    state.setdefault("repo", {})["worktree"] = str(wt)
    out = []
    for i, caption in enumerate(captions):
        name = f"p{tag}{i}.png"
        (wt / name).write_bytes(PNG + f"{tag}{i}".encode())
        out.append({"path": name, "caption": caption, "role": role})
    return out


def finding(title="Net is floating", files=("a.py",), attachments=(), **kw):
    return {"severity": "major", "title": title, "suggested_fix": "fix", "files": list(files),
            "attachments": list(attachments), **kw}


def put(cfg, state, *findings, run_id="001-conformance_reviewer", decisions=()):
    answer = {"findings": list(findings)}
    if decisions:
        answer["decisions"] = list(decisions)
    _decisions, note = ATT.record(cfg, state, "conformance_reviewer", run_id, answer)
    assert note is None, note


def key(state, title="Net is floating", files=("a.py",)):
    return FU.finding_key(state.get("spec_id"), title, list(files))


@pytest.fixture
def env(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data")}
    state = {"id": "C-1", "project": "Proj", "spec_id": "SPEC-0001", "repo": {}}
    return cfg, state, tmp_path


def index(cfg, state):
    return ATT.project_dir(cfg, state["project"]) / "index.jsonl"


def raw_row(cfg, state, files, **over):
    row = {"owner": "finding", "campaign": state["id"], "key": "k", "files": files, **over}
    with index(cfg, state).open("a") as fh:
        fh.write(json.dumps(row) + "\n")


def entry(sha="ab" * 32, **over):
    return {"sha256": sha, "type": "image/png", "caption": "", "role": "evidence", **over}


# ---- the lookup -------------------------------------------------------------------------------

def test_lookup_gives_this_campaigns_finding_pictures_by_key(env):
    cfg, state, tmp = env
    shot = pics(state, tmp, "Before")
    other = pics(state, tmp, "other campaign", tag="o")
    dec = pics(state, tmp, "a decision", tag="d")
    put(cfg, state, finding(attachments=shot),
        decisions=[{"title": "d", "reason": "r", "attachments": dec}])
    put(cfg, dict(state, id="C-2"), finding("Elsewhere", attachments=other))
    found = ATT.finding_pictures(cfg, state)
    assert list(found) == [key(state)]
    (one,) = found[key(state)]
    assert set(one) == {"sha256", "role", "caption", "path"}
    assert (one["role"], one["caption"]) == ("before", "Before")
    assert Path(one["path"]).is_absolute() and Path(one["path"]).read_bytes() == PNG + b"0"
    assert Path(one["path"]).name == f"{one['sha256']}.png"


def test_one_entry_per_checksum_and_the_later_role_and_caption_win(env):
    cfg, state, tmp = env
    two = pics(state, tmp, "first", "second")
    put(cfg, state, finding(attachments=two))
    again = [dict(two[0], caption="redrawn\nover two\r\n lines", role="proposed")]
    put(cfg, state, finding(attachments=again), run_id="002-conformance_reviewer")
    found = ATT.finding_pictures(cfg, state)[key(state)]
    assert [(f["role"], f["caption"]) for f in found] == [
        ("proposed", "redrawn over two lines"), ("before", "second")]


def test_a_stored_multi_line_caption_is_collapsed(env):
    cfg, state, _tmp = env
    index(cfg, state).parent.mkdir(parents=True)
    raw_row(cfg, state, [entry(caption="one\ntwo\t three")])
    assert ATT.finding_pictures(cfg, state)["k"][0]["caption"] == "one two three"


def test_entries_without_a_checksum_or_a_stored_type_are_skipped(env):
    cfg, state, _tmp = env
    index(cfg, state).parent.mkdir(parents=True)
    raw_row(cfg, state, [entry("../../etc/passwd"), entry("AB" * 32), entry(None),
                         entry("cd" * 32, type="text/html"), "junk"])
    raw_row(cfg, state, [entry("ef" * 32)], key=["unhashable"])
    raw_row(cfg, state, [entry("12" * 32, type="image/jpeg")])
    found = ATT.finding_pictures(cfg, state)
    # the record holding "junk" is left out as a whole from the bad entry on
    assert [Path(f["path"]).name for f in found["k"]] == ["12" * 32 + ".jpg"]
    assert list(found) == ["k"]


def test_lookup_of_a_missing_store_a_torn_line_and_a_read_error(env):
    cfg, state, tmp = env
    assert ATT.finding_pictures(cfg, state) == {}
    assert not ATT.store_root(cfg).exists()                 # reading creates nothing
    put(cfg, state, finding(attachments=pics(state, tmp, "x")))
    with index(cfg, state).open("a") as fh:
        fh.write('{"owner": "finding", "campa')
    assert len(ATT.finding_pictures(cfg, state)[key(state)]) == 1
    index(cfg, state).unlink()
    index(cfg, state).mkdir()                               # reading it raises
    assert ATT.finding_pictures(cfg, state) == {}
    assert ATT.finding_pictures({}, state) == {}


def test_short_refs():
    def ref(n, caption="", role="before"):
        return {"sha256": f"{n}" * 64, "role": role, "caption": caption, "path": "/p"}
    assert ATT.short_refs([ref(1, "Caption"), ref(2, role="evidence")]) == \
        'before 111111111111 "Caption"; evidence 222222222222'
    assert ATT.short_refs([ref(1, "c" * 61)]) == f'before 111111111111 "{"c" * 60}"'
    assert ATT.short_refs([ref(n) for n in (1, 2, 3)]).count("before") == 3
    assert "more" not in ATT.short_refs([ref(n) for n in (1, 2, 3)])
    assert ATT.short_refs([ref(n) for n in (1, 2, 3, 4, 5)]) == (
        "before 333333333333; before 444444444444; before 555555555555; +2 more")


# ---- the fix brief ----------------------------------------------------------------------------

def rendered(cfg, state, brief):
    return PS.render_pending_brief(brief, ATT.finding_pictures(cfg, state), state.get("spec_id"))


def verdict(*findings, brief="see findings", score=50):
    return {"verdict": "fix", "score": score, "fix_brief": brief, "findings": list(findings),
            "ac_assessment": []}


def fix_brief(verdicts, profile=BAL):
    tri = Q.triage_reviews(verdicts, profile)
    return {"source": "review", **Q.review_brief(verdicts, tri, 80)}


def paths_in(text):
    return re.findall(r"^  picture .*?: (/.*)$", text, re.M)


@pytest.mark.parametrize("reviewers", [1, 2])
def test_a_review_fix_brief_names_each_findings_pictures(env, reviewers):
    cfg, state, tmp = env
    f = finding(attachments=pics(state, tmp, "The net", ""))
    put(cfg, state, f)
    plain = finding("No picture here", files=["b.py"])
    verdicts = {"conformance_reviewer": verdict(f, plain)}
    if reviewers == 2:
        verdicts["test_reviewer"] = verdict(f)
    text = rendered(cfg, state, fix_brief(verdicts))
    lines = text.splitlines()
    at = next(i for i, ln in enumerate(lines) if ln.startswith("- MUST FIX: Net is floating"))
    assert lines[at + 1].startswith('  picture (before) "The net": /')
    assert lines[at + 2].startswith("  picture (before): /")
    assert len(paths_in(text)) == 2 and all(Path(p).is_file() for p in paths_in(text))
    assert lines[-1] == NOTE and text.count(NOTE) == 1


def test_a_brief_names_three_pictures_and_counts_the_rest(env):
    cfg, state, tmp = env
    shots = pics(state, tmp, "a", "b", "c", "d")
    put(cfg, state, finding(attachments=shots[:3]))
    put(cfg, state, finding(attachments=shots[3:]), run_id="002-conformance_reviewer")
    text = rendered(cfg, state, {"must_fix": [{"title": "Net is floating", "files": ["a.py"]}]})
    assert [ln.split(":")[0] for ln in text.splitlines()[1:4]] == [
        '  picture (before) "b"', '  picture (before) "c"', '  picture (before) "d"']
    assert text.splitlines()[4] == "  +1 more"


def test_a_score_only_brief_names_the_pictures_of_its_findings(env):
    cfg, state, tmp = env
    f = finding(attachments=pics(state, tmp, "Weighty"), severity="minor")
    put(cfg, state, f)
    strict = {"review": dict(BAL["review"], pass_score=99)}
    verdicts = {"conformance_reviewer": dict(verdict(f), verdict="pass")}
    tri = Q.triage_reviews(verdicts, strict)
    assert tri["score_only"] and tri["outcome"] == "fix"
    brief = Q.review_brief(verdicts, tri, 99)
    assert '"Weighty"' in rendered(cfg, state, brief)


def spec_review_brief_of(build, finding_):
    review = {"verdict": "revise", "findings": [finding_], "rationale": "r",
              "spec_sha256": "a" * 64}
    return build(review)


@pytest.mark.parametrize("build", [lambda r: Q._spec_review_brief({}, r), SR.revision_brief],
                         ids=["spec_review_brief", "revision_brief"])
@pytest.mark.parametrize("files", [["docs/x.md"], None])
def test_both_spec_review_briefs_name_pictures_through_ref(env, build, files):
    cfg, state, tmp = env
    f = {"severity": "major", "title": "Unclear design", "section": "Design", "detail": "d",
         "attachments": pics(state, tmp, "Plan")}
    if files:
        f["files"] = files
    put(cfg, state, f)
    brief = spec_review_brief_of(build, f)
    assert brief["must_fix"][0]["ref"] == {"title": "Unclear design", "files": files}
    assert brief["must_fix"][0]["title"] == "[major] Unclear design (Design)"
    text = rendered(cfg, state, brief)
    assert '  picture (before) "Plan": /' in text and text.endswith(NOTE)


def test_without_pictures_the_brief_is_unchanged(env):
    cfg, state, tmp = env
    brief = {"source": "s", "fix_brief": "b", "human_notes": ["n"], "suggested_splits": ["x"],
             "must_fix": ["a string", {"title": "T", "files": ["a.py"], "detail": "d"},
                          {"title": "U", "files": None, "ref": "junk"}]}
    before = PS.render_pending_brief(brief)
    assert rendered(cfg, state, brief) == before
    assert PS.render_pending_brief(brief, {}, "SPEC-0001") == before
    put(cfg, state, finding("Something else", attachments=pics(state, tmp, "x")))
    assert rendered(cfg, state, brief) == before and NOTE not in before
    assert rendered(cfg, state, None) == "(none)"


def test_a_brief_holds_nothing_from_the_answer_but_the_stored_names(env):
    cfg, state, tmp = env
    shots = pics(state, tmp, "Shown", tag="SECRETPATH")
    f = finding(attachments=shots, about=["SECRET-about"], metadata={"net": ["SECRET-meta"]})
    put(cfg, state, f, decisions=[{"title": "SECRET-decision", "reason": "r",
                                   "attachments": pics(state, tmp, "SECRET-dcap", tag="d")}])
    text = rendered(cfg, state, fix_brief({"conformance_reviewer": verdict(f)}))
    assert '"Shown"' in text and "SECRET" not in text


@pytest.mark.parametrize("kind", ["feature", "fixforward"])
def test_the_prompt_variable_is_keyed_by_the_states_spec_id(env, kind):
    cfg, state, tmp = env
    state.update(kind=kind, red_episode=1, red_brief="b")
    if kind == "fixforward":
        state["spec_id"] = None
    f = finding(attachments=pics(state, tmp, "Seen"))
    put(cfg, state, f)
    state["pending_brief"] = {"must_fix": [{"title": f["title"], "files": f["files"]}]}
    ctx = PS.build_context(cfg, state)
    assert '  picture (before) "Seen": /' in ctx["pending_brief"]
    assert state["pending_brief"] == {"must_fix": [{"title": f["title"], "files": f["files"]}]}


# ---- escalations ------------------------------------------------------------------------------

def review_state(*findings, score=50):
    return {"verdicts": {"conformance_reviewer": verdict(*findings, score=score)}}


def campaign(tmp_path, cfg, findings, **park):
    """A parked campaign with a stored code review of `findings`, whose pictures are stored."""
    cid = _parked(cfg, **park)
    st = S.read_state(cfg, cid)
    st["last_review"] = review_state(*findings)
    put(cfg, st, *findings)
    st.pop("repo")
    st["repo"] = {"base": "main"}
    S.write_state(cfg, st)
    return cid, st


def facts(cfg, cid=CID, **kw):
    return ESC.plan_escalate(cfg, cid, question="ship it?", **kw)["facts"]


def shot_state(cfg):
    return {"id": CID, "spec_id": CID[:9], "project": "Meta-Tools"}


@pytest.mark.parametrize("mode", ["parked", "deferred", "park_requested"])
def test_an_escalation_lists_the_pictures_of_its_findings(tmp_path, mode):
    cfg = _cfg(tmp_path)
    state = shot_state(cfg)
    long_title = "Net is floating " + "x" * 100
    f = finding(long_title, attachments=pics(state, tmp_path, "The net"))
    plain = finding("Nothing to see")
    if mode == "park_requested":
        cid = _camp(cfg, "IMPLEMENTING", last_review=review_state(f, plain))
    else:
        cid = _camp(cfg, "PARKED", last_review=review_state(f, plain),
                    park={"reason": "loop_exhausted", "detail": "d",
                          "resume_to": "IMPLEMENTING"})
    put(cfg, state, f)
    plan = ESC.plan_escalate(cfg, cid, question="ship it?", facts=["mine"],
                             defer=mode == "deferred")
    got = plan["facts"]
    sha = ATT.finding_pictures(cfg, state)[key(state, long_title)][0]["sha256"]
    assert got[-2:] == [
        f'pictures of conformance_reviewer#0 "{long_title[:80]}…": before {sha[:12]} "The net"',
        f"list the pictures: nw attachments list --campaign {cid}"]
    assert "mine" in got[:-2] and len([x for x in got if x.startswith("pictures of")]) == 1
    if mode == "deferred":
        assert got.index("mine") > 0 and got[0].startswith("parked loop_exhausted")
    assert ESC.apply_escalate(cfg, plan)["facts"] == got


def test_an_escalation_lists_at_most_ten_findings_once_per_key(tmp_path):
    cfg = _cfg(tmp_path)
    state = shot_state(cfg)
    shot = pics(state, tmp_path, "c")
    found = [finding(f"problem number {chr(97 + i)}", attachments=shot) for i in range(12)]
    cid = _camp(cfg, "PARKED", last_review=review_state(*found, found[0]),
                park={"reason": "loop_exhausted", "detail": "d", "resume_to": "IMPLEMENTING"})
    put(cfg, state, *found)
    got = facts(cfg, cid)
    assert len([x for x in got if x.startswith("pictures of ")]) == 10
    assert got[-2] == "and pictures of 2 more findings"
    assert got[-1].startswith("list the pictures:")


def test_a_plan_that_joins_an_open_record_gets_no_picture_facts(tmp_path):
    cfg = _cfg(tmp_path)
    state = shot_state(cfg)
    f = finding(attachments=pics(state, tmp_path, "c"))
    cid = _camp(cfg, "PARKED", last_review=review_state(f),
                park={"reason": "loop_exhausted", "detail": "d", "resume_to": "IMPLEMENTING"})
    put(cfg, state, f)
    first = ESC.apply_escalate(cfg, ESC.plan_escalate(cfg, cid, question="ship it?"))
    again = ESC.plan_escalate(cfg, cid, question="ship it?", facts=["mine"])
    assert again["existing"] == first["id"] and again["facts"] == ["mine"]


def test_a_question_without_a_campaign_gets_no_picture_facts(tmp_path):
    cfg = _cfg(tmp_path)
    state = shot_state(cfg)
    put(cfg, state, finding(attachments=pics(state, tmp_path, "c")))
    plan = ESC.plan_escalate(cfg, None, question="ship it?", facts=["mine"], frm="conductor",
                             topic="scope")
    assert plan["facts"] == ["mine"]


def test_an_escalation_without_pictures_keeps_its_facts(tmp_path):
    cfg = _cfg(tmp_path)
    cid = _camp(cfg, "PARKED", last_review=review_state(finding()),
                park={"reason": "loop_exhausted", "detail": "d", "resume_to": "IMPLEMENTING"})
    assert facts(cfg, cid, facts=["mine"]) == ["mine"]
    state = shot_state(cfg)
    put(cfg, state, finding("not in the review", attachments=pics(state, tmp_path, "c")))
    assert facts(cfg, cid, facts=["mine"]) == ["mine"]


def spec_parked(cfg, tmp_path, monkeypatch, detail, **over):
    state = shot_state(cfg)
    f = {"title": "Unclear design", "severity": "major", "files": [],
         "attachments": pics(state, tmp_path, "Plan", role="proposed")}
    cid = _camp(cfg, "PARKED", spec={"id": CID[:9]}, spec_review={"sha": "a" * 64},
                park={"reason": "spec_review_exhausted", "detail": detail,
                      "resume_to": "SPEC_WRITING"}, **over)
    put(cfg, state, f, run_id="002-spec_reviewer")
    monkeypatch.setattr(Q.SR, "load_review", lambda *_a: {"findings": [f]})
    return cid


@pytest.mark.parametrize("detail,over", [
    (Q._UNCHANGED_SPEC_REVIEW_DETAIL, {}),
    (Q._REWORK_LIMIT_DETAIL, {"judge_rework": {"reviews": 3}})], ids=["unchanged", "rework"])
def test_an_escalation_of_a_parked_spec_review_lists_its_pictures(tmp_path, monkeypatch,
                                                                detail, over):
    cfg = _cfg(tmp_path)
    cid = spec_parked(cfg, tmp_path, monkeypatch, detail, **over)
    got = facts(cfg, cid)
    assert got[0].startswith('pictures of major "Unclear design": proposed ')
    assert got[0].endswith('"Plan"') and got[1].endswith(f"--campaign {cid}") and len(got) == 2


def test_another_spec_review_park_gets_no_picture_facts(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    cid = spec_parked(cfg, tmp_path, monkeypatch, "accept failed: x")
    assert facts(cfg, cid) == []


@pytest.mark.parametrize("what", ["finding_pictures", "answerable_findings"])
def test_a_failing_lookup_still_creates_the_record(tmp_path, monkeypatch, what):
    cfg = _cfg(tmp_path)
    state = shot_state(cfg)
    f = finding(attachments=pics(state, tmp_path, "c"))
    cid = _camp(cfg, "PARKED", last_review=review_state(f),
                park={"reason": "loop_exhausted", "detail": "d", "resume_to": "IMPLEMENTING"})
    put(cfg, state, f)

    def boom(*_a, **_k):
        raise RuntimeError("boom")
    monkeypatch.setattr(ATT if what == "finding_pictures" else ESC, what, boom)
    plan = ESC.plan_escalate(cfg, cid, question="ship it?", facts=["mine"])
    assert plan["facts"] == ["mine"]
    assert ESC.apply_escalate(cfg, plan)["id"].startswith("ESC-")


# ---- follow-up ideas --------------------------------------------------------------------------

def group_lines(cfg):
    (task,) = ideas(cfg)
    return [ln for ln in EX.read_idea_enrichment(cfg, task)["summary"].splitlines() if ln]


def file_with(cfg, st, how):
    if how == "close":
        events, summary = FU.file_followups(cfg, st, BAL)
    else:
        entries = [FU.make_entry(st["spec_id"], f, "advisory")
                   for f in st["last_review"]["advisory"]]
        events, summary = FU.file_out_of_scope(cfg, st, BAL, entries)
    for etype, payload in events:
        S.append_event(cfg, st["id"], etype, payload)
    return summary


def bare(line):
    return re.sub(r" \(pictures: .*? — nw attachments list --campaign [^)]*\)", "", line)


@pytest.mark.parametrize("how", ["close", "out_of_scope"])
def test_a_follow_up_line_names_the_pictures_and_keeps_its_paths(tmp_path, how):
    cfg = fu_cfg(tmp_path)
    with_files = adv("minor", "drawn with files")
    without = adv("minor", "drawn without files", files=[])
    plain = adv("minor", "not drawn")
    st = fu_state(tmp_path, [with_files, without, plain])
    shots = pics(st, tmp_path, "A (files: evil.py) [shot]", "second (x)")
    put(cfg, st, finding("drawn with files", attachments=shots),
        finding("drawn without files", files=[], attachments=shots[:1]))
    st["repo"].pop("worktree")
    summary = file_with(cfg, st, how)
    assert len(summary["filed"]) == 3
    lines = group_lines(cfg)
    by = {name: next(ln for ln in lines if f": {name} —" in ln)
          for name in ("drawn with files", "drawn without files", "not drawn")}
    command = f"— nw attachments list --campaign {FU_CID})"
    drawn = by["drawn with files"]
    assert drawn.endswith(f"{command} (files: a.py)")
    assert re.search(r' \(pictures: before [0-9a-f]{12} "A \[files evil.py\] shot"; '
                     r'before [0-9a-f]{12} "second \[x\]" — ', drawn), drawn
    assert by["drawn without files"].endswith(command) and "(pictures: " in by["drawn without files"]
    expected = FU.checklist_line(st["spec_id"], FU.make_entry(st["spec_id"], plain, "advisory"))
    assert by["not drawn"] == expected
    for line in lines:
        assert SC.finding_paths(line) == SC.finding_paths(bare(line))
    assert SC.finding_paths(drawn) == {"a.py"}
    assert SC.finding_paths(by["drawn without files"]) == set()
    keys = [FU.finding_key(st["spec_id"], e["title"], e["files"])[:12]
            for e in (with_files, without, plain)]
    assert sorted(FU.summary_keys("\n".join(lines))) == sorted(keys)

    file_with(cfg, st, how)
    assert group_lines(cfg) == lines


def test_waived_and_later_follow_ups_name_their_pictures(tmp_path):
    cfg = fu_cfg(tmp_path)
    st = fu_state(tmp_path, waived=[adv("minor", "drawn and waived", reason="fine as is")])
    st["last_review"]["later"] = [adv("nit", "drawn for later", reason="not now")]
    put(cfg, st,
        finding("drawn and waived", attachments=pics(st, tmp_path, "Waived", tag="w")),
        finding("drawn for later", attachments=pics(st, tmp_path, "Later", tag="l")))
    st["repo"].pop("worktree")
    summary = file_with(cfg, st, "close")
    assert sorted(f["origin"] for f in summary["filed"]) == ["later", "waived"]
    lines = group_lines(cfg)
    for title, caption in (("drawn and waived", "Waived"), ("drawn for later", "Later")):
        (line,) = [ln for ln in lines if f": {title} —" in ln]
        assert f'"{caption}" — nw attachments list --campaign {FU_CID}) (files: a.py)' in line
