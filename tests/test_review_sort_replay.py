"""SPEC-0688 AC14: a recorded review whose small findings alone cost a loop, replayed without a
sort, with the waivers of the old triager prompt, and with the sort the real model gave for the new
prompt (`fixtures/review_sort/spec-0394-loop1.json`, unedited; the spec's Test plan names the run).
"""
import json
import re
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from nightwright.agentic import followups as FU
from nightwright.agentic import queue as Q
from nightwright.agentic.personas import get_persona
from nightwright.agentic.profiles import builtin_profiles
from nightwright.agentic.runner import _conforms

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parent / "fixtures"
RUNS = FIXTURES / "agentic_history/agentic/campaigns/SPEC-0394-20261102-ae5b/runs"
SORT = json.loads((FIXTURES / "review_sort/spec-0394-loop1.json").read_text(encoding="utf-8"))
PROFILE = builtin_profiles()["balanced"]       # the campaign ran `thorough`, where 78 fails too


def output(run):
    return json.loads((RUNS / run / "result.json").read_text(encoding="utf-8"))["structured_output"]


@pytest.fixture
def verdicts():
    return {run[4:]: dict(output(run), loop=0)
            for run in ("004-conformance_reviewer", "005-test_reviewer", "006-adversarial_reviewer")}


@pytest.fixture
def state(verdicts):
    return {"id": "SPEC-0394-replay", "spec_id": "SPEC-0394", "project": "Meta-Tools",
            "counters": {"loops": 0}, "spec": {"rel_path": "docs/s.md"},
            "last_review": {"verdicts": verdicts}}


def test_unsorted_and_with_the_old_waivers_the_review_is_a_fix(verdicts):
    out = Q.triage_reviews(verdicts, PROFILE)
    assert (out["outcome"], out["score"], out["score_only"]) == ("fix", 72, True)
    assert Q.needs_triager(out, PROFILE)
    old = [w["id"] for w in output("007-review_triager")["waive"]]
    out = Q.triage_reviews(verdicts, PROFILE, old)
    assert (len(old), out["outcome"], out["score"]) == (3, "fix", 78)


def test_the_recorded_sort_covers_every_offered_finding(state):
    assert _conforms(SORT, get_persona("review_triager").schema)
    offered = [x["id"] for x in json.loads(Q._triage_input(state, PROFILE))["findings"]]
    assert len(offered) == 10 and sorted(d["id"] for d in SORT["sort"]) == sorted(offered)


def test_the_recorded_sort_routes_by_the_rules_and_loses_nothing(tmp_path, state, verdicts):
    accepted, ignored = Q._accept_sort(state, PROFILE, Q._sort_items(SORT))
    assert ignored == [] and len(accepted) == 10
    ids = {d: {x["id"] for x in accepted if x["decision"] == d} for d in Q.SORT_DECISIONS}
    out = Q.triage_reviews(verdicts, PROFILE, sorted_=accepted)
    # every finding is sorted and there is no major: only a `fix_now` can send it back
    assert (out["score"], out["unsorted"]) == (100, [])
    assert out["outcome"] == ("fix" if ids["fix_now"] else "pass")
    assert {x["id"] for x in out["blocking"]} == ids["fix_now"]

    later = Q._later_findings(out, PROFILE)
    org = tmp_path / "org"
    org.mkdir()
    cfg = {"org_files": [str(org)], "org_todo_keywords": ["TODO", "|", "DONE"],
           "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "DROPPED"],
           "timezone": "America/New_York", "_tz": ZoneInfo("America/New_York"),
           "data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
           "org_capture_file": str(org / "inbox.org"), "org_ideas_file": str(org / "ideas.org"),
           "specs_dir": str(tmp_path / "specs"), "agentic": {}}
    state["repo"] = {"root": str(tmp_path)}
    state["last_review"] = {"advisory": out["advisory"], "later": later, "waived": []}
    _events, summary = FU.file_followups(cfg, state, PROFILE)
    assert (summary["capped"], summary["unfiled"], summary["dropped"]) == ([], [], [])

    idea = re.sub(r"\s+", " ", "".join(p.read_text(encoding="utf-8") for p in org.glob("*.org")))
    waived = {x["title"] for x in accepted if x["decision"] == "waive" and x["reason"]}
    brief = {x["title"] for x in out["blocking"]}
    for x in accepted:
        title = re.sub(r"\s+", " ", x["title"])
        assert [title in idea, x["title"] in waived, x["title"] in brief].count(True) == 1, title
