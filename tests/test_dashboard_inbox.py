"""SPEC-0403: the decisions inbox of `nw.dashboard.v1`, built over the seeded inbox fixture."""
import datetime as dt
import re
from pathlib import Path

import pytest
from identity_fixtures import without_names_files

from fixtures.dashboard_data import (DEC_QUESTION, I_ANS, I_BAD, I_DEC, I_DIRTY,
                                     I_OFF, I_WD, LONG_DETAIL, UNMET_AC, seed_inbox)
from test_dashboard_readonly import tree
from nightwright.agentic import escalations as ESC
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import inbox as IB
from nightwright.agentic.dashboard import snapshot as SN

pytestmark = pytest.mark.fast

ENTRY_KEYS = {"id", "created", "by", "askers", "idea_id", "kind", "question", "question_text", "options",
              "recommendation", "facts", "campaign", "spec_id", "spec_title", "project", "park",
              "answerable", "pending", "why_not", "forms", "findings", "unmet_acs", "effects"}
SKILL = Path(__file__).resolve().parents[1] / "skills" / "nw-conduct" / "SKILL.md"


@pytest.fixture(scope="module")
def fx(tmp_path_factory):
    return seed_inbox(tmp_path_factory.mktemp("inbox"))


@pytest.fixture(scope="module")
def inbox(fx):
    return SN.build(fx["cfg"])["inbox"]


def by_id(inbox):
    return {e["id"]: e for e in inbox["escalations"]}


def test_entries_are_the_open_records_in_created_order_with_every_field(fx, inbox):
    escs = inbox["escalations"]
    assert [e["id"] for e in escs] == ["ESC-0004", "ESC-0001", "ESC-0002", "ESC-0003",
                                       "ESC-0005", "ESC-0006"]
    assert {r["id"] for r in ESC.list_all(fx["cfg"], "open")} == {e["id"] for e in escs}
    for e in escs:
        if e["id"] != "ESC-0005":
            assert set(e) - {"identity"} == ENTRY_KEYS, (e["id"], set(e) ^ ENTRY_KEYS)
    e = by_id(inbox)["ESC-0001"]
    assert e["question"] == "Waive the review?" and e["question_text"] == DEC_QUESTION
    assert e["options"] == [{"n": 1, "label": "Waive and resume"}, {"n": 2, "label": "Abandon"}]
    assert e["recommendation"] == 1 and e["facts"] == ["loops: 3", "cost: $4.10"]
    assert (e["campaign"], e["spec_id"], e["project"], e["by"]) == (
        I_DEC, "SPEC-9911", "Meta-Tools", "conductor")
    assert e["park"] == {"reason": "human_decision", "escalated_from": "loop_exhausted",
                         "resume_to": "IMPLEMENTING",
                         "parked_at": S.read_state(fx["cfg"], I_DEC)["park"]["since"],
                         "detail": "ESC-0001: q"}
    c = by_id(inbox)["ESC-0004"]
    assert c["facts"] == ["one fact"] and c["options"] == [] and c["park"] is None
    assert by_id(inbox)["ESC-0002"]["park"] is None            # not PARKED yet


def test_findings_are_answerable_findings_projected_and_cut(fx, inbox):
    e = by_id(inbox)["ESC-0001"]
    st = S.read_state(fx["cfg"], I_DEC)
    raw = ESC.answerable_findings(fx["cfg"], st, "ESC-0001")
    synthetic = ESC._review_findings(fx["cfg"], st)[2]
    assert [f["id"] for f in e["findings"]] == [f["id"] for f in raw] == [
        "conformance_reviewer#0", "conformance_reviewer#1", "conformance_reviewer#ac0"]
    for got, f in zip(e["findings"], raw):
        assert set(got) == set(IB.FINDING_KEYS)
        assert got["synthetic"] is (f["id"] in synthetic)
        for k in ("personas", "severity", "files"):
            assert got[k] == f[k]
    long = e["findings"][1]["detail"]
    assert len(long) == IB.FINDING_TEXT_MAX + 1 and long.endswith("…")
    assert long[:-1] == LONG_DETAIL[:IB.FINDING_TEXT_MAX]
    assert e["findings"][2]["synthetic"] is True and e["findings"][2]["detail"] is None
    assert e["unmet_acs"] == ESC.unmet_acs(fx["cfg"], st, "ESC-0001") == [UNMET_AC]
    for i in ("ESC-0004", "ESC-0006"):
        assert by_id(inbox)[i]["findings"] == by_id(inbox)[i]["unmet_acs"] == []


def test_forms_and_effects(inbox):
    got = {i: e.get("forms") for i, e in by_id(inbox).items()}
    assert got == {"ESC-0001": ["choose", "text", "override"], "ESC-0002": ["choose", "text"],
                   "ESC-0003": ["text"], "ESC-0004": ["text"], "ESC-0005": None,
                   "ESC-0006": ["choose", "text"]}
    for i, e in by_id(inbox).items():
        if e.get("forms") is None:
            continue
        assert list(e["effects"]) == e["forms"]
        if e["kind"] == "worker_lost":
            assert set(e["effects"].values()) == {IB.EFFECTS_WORKER_LOST}
        else:
            assert e["effects"] == {f: IB.EFFECTS[f] for f in e["forms"]}
    # no override without a campaign, or with nothing to waive or attest
    assert IB.forms_of([{"n": 1}], False, [{"id": "x"}], ["ac"]) == ["choose", "text"]
    assert IB.forms_of([], True, [], []) == ["text"]
    assert IB.forms_of([], True, [], ["ac"]) == ["text", "override"]


def test_answerable_pending_and_why_not(inbox):
    got = {i: (e["answerable"], e["pending"], e["why_not"]) for i, e in by_id(inbox).items()}
    assert got == {"ESC-0001": (True, False, None),
                   "ESC-0002": (False, True, "not parked yet"),
                   "ESC-0003": (False, False, "campaign is IMPLEMENTING"),
                   "ESC-0004": (True, False, None),
                   "ESC-0005": (False, False, "campaign state unreadable"),
                   "ESC-0006": (True, False, None)}
    assert IB._status({"state": "RUNNING"}) == (False, False, "campaign is RUNNING")
    assert IB._status(None) == (True, False, None)


def _args(e, form):
    if form == "choose":
        return {"choose": str(e["options"][0]["n"])}
    if form == "text":
        return {"text": "go"}
    if e["findings"]:
        return {"waive": [e["findings"][0]["id"]], "reason": "checked"}
    return {"attest": [e["unmet_acs"][0]], "reason": "checked"}


def test_plan_answer_agrees_with_the_inbox(fx, inbox):
    cfg = fx["cfg"]
    for e in inbox["escalations"]:
        if e["answerable"]:
            for form in e["forms"]:
                plan = ESC.plan_answer(cfg, e["id"], **_args(e, form), by="human")
                assert plan["answer"]["kind"] == form
        else:
            with pytest.raises(ValueError):
                ESC.plan_answer(cfg, e["id"], text="go")
    # every offered finding id and unmet AC text is one `--waive` / `--attest` accepts
    e1 = by_id(inbox)["ESC-0001"]
    for f in e1["findings"]:
        ESC.plan_answer(cfg, "ESC-0001", waive=[f["id"]], reason="r")
    for a in e1["unmet_acs"]:
        ESC.plan_answer(cfg, "ESC-0001", attest=[a], reason="r")
    # the forms left out are refused too: no options, no campaign
    with pytest.raises(ValueError, match="no options"):
        ESC.plan_answer(cfg, "ESC-0004", choose="1")
    with pytest.raises(ValueError, match="no campaign"):
        ESC.plan_answer(cfg, "ESC-0006", attest=["x"], reason="r")


def test_parks_are_needs_you_rows_without_an_open_escalation(fx, inbox):
    dp = Q.dashboard_payload(fx["cfg"])
    rows = {r["campaign"]: r for r in dp["needs_you"]}
    parks = {p["campaign"]: p for p in inbox["parks"]}
    assert set(rows) == {I_DEC, I_OFF, I_WD}      # SPEC-0547: I_DIRTY is the conductor's
    assert set(parks) == {I_OFF, I_WD}                             # I_DEC has ESC-0001
    handling = {r["campaign"]: r for r in dp["conductor_handling"]}
    assert I_DIRTY in handling
    assert handling[I_ANS]["why"] == Q.ANSWERED_WHY       # SPEC-0704: answered, not the human's
    assert "main_dirty" not in IB.HOST_FIX
    for cid, p in parks.items():
        assert set(p) == set(rows[cid]) | {"inbox_state", "fix", "identity"}
        assert SN._strip({k: p[k] for k in rows[cid]}) == SN._strip(rows[cid])
    assert parks[I_OFF]["inbox_state"] == "needs_host"
    assert parks[I_OFF]["fix"] == (
        "On the host: move any work off the current branch of `the project repo`, switch it "
        f"back to its base branch, then `nw queue resume {I_OFF}`.")
    # latest by created: the withdrawn ESC-0009, not the older answered ESC-0008
    assert parks[I_WD]["inbox_state"] == "needs_decision"
    assert parks[I_WD]["fix"] == IB.HOST_FIX["needs_decision"].replace("<cid>", I_WD)


def test_park_entries_other_reason_and_missing_escalation(fx):
    rows = [{"campaign": "C-X", "park": {"reason": "spec_write_failed"}},
            {"campaign": "C-Y", "park": {"reason": "human_decision"}}]
    out = IB.park_entries(fx["cfg"], rows)
    assert [(p["inbox_state"], p["fix"]) for p in out] == [
        ("needs_host", "On the host: `nw campaign log C-X --tail 20`."),
        ("needs_decision", IB.HOST_FIX["needs_decision"].replace("<cid>", "C-Y"))]


def test_unreadable_state_is_one_entry_error(fx, inbox):
    e = by_id(inbox)["ESC-0005"]
    assert e["campaign"] == I_BAD and e["question"] == "Corrupt one?"
    assert e["error"].startswith("JSONDecodeError: ") and e["answerable"] is False
    assert {k for k in e} >= set(IB.SUMMARY_KEYS) | {"question", "error", "answerable"}
    assert len([x for x in inbox["escalations"] if "error" not in x]) == 5


def test_a_raising_entry_builder_fails_that_entry_only(fx, monkeypatch):
    real = ESC.answerable_findings

    def boom(cfg, st, esc_id=None):
        if esc_id == "ESC-0001":
            raise KeyError("verdicts")
        return real(cfg, st, esc_id)
    monkeypatch.setattr(ESC, "answerable_findings", boom)
    got = by_id(IB.build_inbox(fx["cfg"], []))
    assert got["ESC-0001"]["error"] == "KeyError: 'verdicts'"
    assert got["ESC-0001"]["answerable"] is False and got["ESC-0001"]["question"]
    assert got["ESC-0006"]["forms"] == ["choose", "text"]


def test_a_failing_payload_keeps_escalations(fx, monkeypatch):
    def boom(*a, **k):
        raise ValueError("bad")
    monkeypatch.setattr(Q, "dashboard_payload", boom)
    got = SN.build(fx["cfg"])["inbox"]
    assert got["parks"] == {"error": "ValueError: bad"}
    assert len(got["escalations"]) == 6


def test_build_inbox_writes_nothing(fx):
    before = tree(fx["data"])
    for _ in range(5):
        IB.build_inbox(fx["cfg"], Q.dashboard_payload(fx["cfg"])["needs_you"])
        SN.build(fx["cfg"])
    assert without_names_files(tree(fx["data"])) == without_names_files(before)


def test_effects_match_nw_conduct_row():
    assert "REVIEWING" in IB.EFFECTS["override"]
    [row] = [ln for ln in SKILL.read_text(encoding="utf-8").splitlines()
             if ln.startswith("| `escalation_answered` |")]
    for word in ("--to REVIEWING", "`choose`", "`text`"):
        assert word in row, word
    assert re.search(r"SPEC-0342", IB.EFFECTS_WORKER_LOST)


def test_campaignless_human_checkout_is_visible_until_withdrawn(tmp_path, monkeypatch):   # SPEC-0547 AC9
    import json
    import shlex
    from click.testing import CliRunner
    from nightwright.cli import cli
    from test_main_dirty_plan import _escalate_span, _row
    fx = seed_inbox(tmp_path)
    cfg = fx["cfg"]
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    # SPEC-0863: from a checkout the list is that project's; read from outside every one
    monkeypatch.chdir(tmp_path)

    def nw(*args):
        r = CliRunner().invoke(cli, list(args))
        assert r.exit_code == 0, r.output
        return r.output
    root = "/srv/repos/meta-tools"
    span = _escalate_span(_row("parked.main_dirty"))
    span = span.replace("<root>", root).replace("<class>", "branch") \
               .replace("<action>", "save_branch").replace("<question>", "dirty?") \
               .replace("--fact '<command>'", "--fact 'git status'")
    out = json.loads(nw(*shlex.split(span)[1:], "--json"))
    assert out["written"] is True
    esc_id = out["escalation"]["id"]

    def listed():
        return [e for e in json.loads(nw("escalations", "list", "--json"))["escalations"]
                if e["id"] == esc_id]

    def in_inbox():
        return [e for e in SN.build(cfg)["inbox"]["escalations"] if e["id"] == esc_id]
    (rec,) = listed()
    assert rec["topic"] == "human_checkout" and rec["campaign"] is None
    assert f"root: {root}" in rec["facts"]
    (entry,) = in_inbox()
    assert entry["campaign"] is None and entry["question"] == "dirty?"
    nw("escalations", "withdraw", esc_id, "--reason", "cleaned", "--yes")
    assert listed() == [] and in_inbox() == []
    st = S.read_state(cfg, I_DIRTY)                     # a main_dirty campaign stays parked
    assert st["state"] == "PARKED" and st["park"]["reason"] == "main_dirty"


# ---- SPEC-0704 -------------------------------------------------------------------------------

def test_a_steward_s_question_is_in_the_inbox_with_its_identity(fx):
    cfg = fx["cfg"]
    for kw in ({"spec": "SPEC-0688"}, {"question": "Only the project?"}):
        ESC.apply_escalate(cfg, ESC.plan_escalate(
            cfg, None, frm="steward:Meta-Tools", **{"question": "Accept the draft?", **kw}))
    ESC._create(cfg, {"by": "steward:Meta-Tools", "campaign": None, "project": "Meta-Tools",
                      "idea_id": "IDEA-7", "question": "Only the idea?", "options": []})
    snap = SN.build(cfg)
    rows = {e["question"]: e for e in snap["inbox"]["escalations"]}
    draft, plain, idea = (rows[q] for q in ("Accept the draft?", "Only the project?",
                                            "Only the idea?"))
    assert (draft["project"], draft["spec_id"], draft["askers"]) == \
        ("Meta-Tools", "SPEC-0688", ["steward:Meta-Tools"])
    assert draft["answerable"] and draft["effects"]["text"].startswith("The Meta-Tools steward")
    assert plain["project"] == "Meta-Tools" and plain["idea_id"] is None
    assert idea["idea_id"] == "IDEA-7" and "IDEA-7" in str(idea["identity"])


def test_an_answered_park_is_the_conductor_s_until_it_parks_again(fx):
    cfg = fx["cfg"]

    def where():
        dp = Q.dashboard_payload(cfg)
        return [k for k in ("needs_you", "conductor_handling")
                if I_DEC in {r["campaign"] for r in dp[k]}]

    assert where() == ["needs_you"]
    ESC.apply_answer(cfg, ESC.plan_answer(cfg, "ESC-0001", text="go", by="human"))
    assert where() == ["conductor_handling"]
    st = S.read_state(cfg, I_DEC)
    later = dt.datetime.now().astimezone() + dt.timedelta(minutes=5)
    st["park"]["since"] = later.isoformat(timespec="seconds")
    S.write_state(cfg, I_DEC, st)
    assert where() == ["needs_you"]


def test_awaiting_apply_lists_unapplied_answers_outside_needs_you(tmp_path):
    """SPEC-0766."""
    cfg = seed_inbox(tmp_path)["cfg"]
    before = [r["campaign"] for r in Q.dashboard_payload(cfg)["needs_you"]]
    rec = ESC.apply_escalate(cfg, ESC.plan_escalate(cfg, None, question="Tidy up?\nmore",
                                                    frm="conductor"))
    ESC.apply_answer(cfg, ESC.plan_answer(cfg, rec["id"], text="go", by="human"))
    doc = SN.build(cfg)
    parked, row = doc["inbox"]["awaiting_apply"]
    assert (parked["id"], parked["carrier"]) == ("ESC-0007", "conductor")   # SPEC-0821
    assert set(row) == {"id", "subject", "question", "answer", "answered_by", "answered_at",
                        "carrier"}
    assert (row["id"], row["question"], row["answer"], row["answered_by"], row["carrier"]) == (
        rec["id"], "Tidy up?", "text: go", "human", "conductor")
    assert rec["id"] not in {e["id"] for e in doc["inbox"]["escalations"]}
    assert [r["campaign"] for r in doc["needs_you"]] == before
    ESC.apply_applied(cfg, ESC.plan_applied(cfg, rec["id"], result="done", env={}))
    assert [r["id"] for r in IB.build_inbox(cfg, [])["awaiting_apply"]] == ["ESC-0007"]


def test_awaiting_apply_lists_a_still_parked_campaign_answer(tmp_path):
    """SPEC-0821: the seeded `Answered one?` campaign is still parked on its answer."""
    cfg = seed_inbox(tmp_path)["cfg"]
    (row,) = IB.build_inbox(cfg, [])["awaiting_apply"]
    assert (row["id"], row["carrier"], row["answer"]) == ("ESC-0007", "conductor", "text: go")
    cid = ESC.read(cfg, "ESC-0007")["campaign"]
    decision = {"kind": "resume", "rule": "escalation_answered", "rationale": "applied",
                "by": "conductor"}
    Q.apply_resume(cfg, Q.plan_resume(cfg, cid, by="conductor", decision=decision))
    assert IB.build_inbox(cfg, [])["awaiting_apply"] == []
