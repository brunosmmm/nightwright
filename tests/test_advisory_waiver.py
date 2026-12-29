"""SPEC-0540: advisory-only review park waiver — classify and `nw queue waive-advisory`."""
import hashlib
import json
import os
import threading
from pathlib import Path

import pytest
from click.testing import CliRunner

import waits
from test_agentic_e2e import (_git, added, impl_done, make_cfg, make_repo, review, script,
                              write_review)
from test_agentic_declared_reviewers_queue_integration import declare
from nightwright.agentic import cost_policy as CPOL
from nightwright.agentic import decisions as DEC
from nightwright.agentic import escalations as ESC
from nightwright.agentic import gitops as G
from nightwright.agentic import mailbox as MB
from nightwright.agentic import queue as Q
from nightwright.agentic import spec_review as SR
from nightwright.agentic import spec_write as SW
from nightwright.agentic import store as S
from nightwright.agentic.close import SPEC_AT_OPEN
from nightwright.agentic.profiles import SECURITY_CATEGORIES
from nightwright.cli import cli

pytestmark = pytest.mark.fast

CONF, TEST, ADV = "conformance_reviewer", "test_reviewer", "adversarial_reviewer"
PROFILE = {"loop_max": 3, "reviewers": [CONF, TEST, ADV],
           "review": {"pass_score": 80}}
_WAIVER_SENTENCE = (
    "Waived by the conductor: advisory-only review (0 major, 0 must_fix findings)."
)
_WAIVER_LEDGER_NOTE = "conductor waived advisory-only review (0 major, 0 must_fix)"
_WAIVE_REASON = "advisory-only: waived by the conductor"
_COMMIT_TRAILER = "Co-Authored-By: nightwright test <nightwright@test>"
_DECISION_MARK = "Ship `feature.txt`."
_PRIOR_AS_SHIPPED = "- Prior ship note: unchanged body."
_PRIOR_TEST_RECORD = "- prior tests ran"
_ENV = lambda cfg: {"NW_DATA_DIR": cfg["data_dir"]}


def _waiver_bullet(by="conductor"):
    if by == "conductor":
        lead = _WAIVER_SENTENCE
    else:
        lead = f"Waived by {by}: advisory-only review (0 major, 0 must_fix findings)."
    return f"- {lead}"


def _clock_log_index(spec_text: str) -> int:
    pos = 0
    for line in spec_text.splitlines(keepends=True):
        if Q._WAIVER_CLOCK_LOG_HEADING_RE.match(line.rstrip("\r\n")):
            return pos
        pos += len(line)
    return len(spec_text)


def _reviewed(cfg, cid) -> None:
    """HEAD is the commit the stored review saw."""
    st = S.read_state(cfg, cid)
    st["repo"]["head"] = _git(Path(st["repo"]["worktree"]), "rev-parse", "HEAD")
    S.write_state(cfg, cid, st)


def _enrich_spec_for_waiver(worktree: Path, spec_rel: str) -> str:
    spec_path = worktree / spec_rel
    enrich = (
        "\n### As shipped\n\n"
        f"{_PRIOR_AS_SHIPPED}\n\n"
        "### Test record (2026-01-01)\n\n"
        f"{_PRIOR_TEST_RECORD}\n\n"
        "## Clock Log\n\n"
        "- clock entry\n"
    )
    spec_path.write_text(spec_path.read_text().rstrip() + enrich)
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "-m", "enrich spec sections")
    return spec_path.read_text()


def _assert_waive_resume_decision(cfg, cid, rule, *, by="conductor"):
    dec = [d for d in DEC.read(cfg, campaign=cid) if d.get("kind") == "resume"]
    assert dec and dec[-1]["rule"] == rule
    assert dec[-1]["by"] == by
    assert dec[-1]["rationale"] == _WAIVER_LEDGER_NOTE


def _assert_waiver_placement(spec_text: str, *, by="conductor"):
    bullet = _waiver_bullet(by)
    assert bullet in spec_text
    assert _DECISION_MARK in spec_text
    assert _PRIOR_AS_SHIPPED in spec_text
    assert _PRIOR_TEST_RECORD in spec_text
    assert spec_text.find(bullet) < _clock_log_index(spec_text)
    assert spec_text.count(bullet) == 1


def _last_commit_message(worktree) -> str:
    return _git(worktree, "log", "-1", "--format=%B")


def _rv(verdict, *findings, score=88, loop=3, ac_assessment=None):
    return {"verdict": verdict, "score": score,
            "ac_assessment": ac_assessment if ac_assessment is not None else [],
            "fix_brief": "fix", "findings": list(findings), "loop": loop}


def _f(sev, title, files=("a.py",)):
    return {"severity": sev, "title": title, "files": list(files)}


def _score_only_fix_verdicts():
    minors = [_f("minor", f"n{i}") for i in range(5)]
    minors.append(_f("nit", "n5"))
    return {
        CONF: _rv("pass", score=95),
        TEST: _rv("fix", *minors, score=76),
        ADV: _rv("pass", score=90),
    }


def test_classify_conformance_minor_nit_waive():
    detail = "3/3 implement loops used; the conformance review still asks for fixes: fix"
    st = {
        "park": {"reason": "loop_exhausted", "detail": detail},
        "last_review": {"verdicts": _score_only_fix_verdicts(), "waived": []},
    }
    out = Q.classify_advisory_park(st, PROFILE)
    assert out["kind"] == "waive" and out["target"] == "CLOSING"
    assert out["waived"] and all(f["severity"] in ("minor", "nit") for f in out["waived"])
    assert {f["id"] for f in out["waived"]} == {f"{TEST}#{i}" for i in range(6)}
    assert {f["severity"] for f in out["waived"]} == {"minor", "nit"}
    assert {f["title"] for f in out["waived"]} == {f"n{i}" for i in range(6)}


def test_classify_conformance_refuses_major():
    detail = "3/3 implement loops used; the conformance review still asks for fixes: x"
    major = _f("major", "blocker")
    st = {
        "park": {"reason": "loop_exhausted", "detail": detail},
        "last_review": {"verdicts": {
            CONF: _rv("fix", major, score=70),
            TEST: _rv("pass", score=90),
            ADV: _rv("pass", score=95),
        }, "waived": []},
    }
    out = Q.classify_advisory_park(st, PROFILE)
    assert out["kind"] == "refuse" and out["message"] == "unresolved major or must_fix findings"
    assert len(out["findings"]) == 1
    assert out["findings"][0]["id"] == f"{CONF}#0"
    assert out["findings"][0]["severity"] == "major"
    assert out["findings"][0]["title"] == "blocker"


def test_classify_conformance_refuses_must_fix_and_synthetic_ac():
    detail = "3/3 implement loops used; the conformance review still asks for fixes: x"
    must = _f("must_fix", "ship stopper")
    ac_st = {
        "park": {"reason": "loop_exhausted", "detail": detail},
        "last_review": {"verdicts": {
            CONF: _rv("pass", _f("minor", "n0"),
                      ac_assessment=[{"ac": "AC one", "met": False}], score=81),
            TEST: _rv("pass", score=90),
            ADV: _rv("pass", score=95),
        }, "waived": []},
    }
    out = Q.classify_advisory_park(ac_st, PROFILE)
    assert out["kind"] == "refuse"
    f = out["findings"][0]
    assert f["id"] == f"{CONF}#ac0" and f["severity"] == "major" and f["title"] == "AC one"

    must_st = {
        "park": {"reason": "loop_exhausted", "detail": detail},
        "last_review": {"verdicts": {
            CONF: _rv("fix", must, score=60),
            TEST: _rv("pass", score=90),
            ADV: _rv("pass", score=95),
        }, "waived": []},
    }
    out2 = Q.classify_advisory_park(must_st, PROFILE)
    assert out2["findings"][0]["severity"] == "must_fix"


def test_classify_demoted_adversarial_left_advisory():
    detail = "3/3 implement loops used; the conformance review still asks for fixes: x"
    minors = [_f("minor", f"n{i}") for i in range(6)]
    st = {
        "park": {"reason": "loop_exhausted", "detail": detail},
        "last_review": {"verdicts": {
            CONF: _rv("pass", score=95, loop=3),
            TEST: _rv("fix", *minors, score=76, loop=3),
            ADV: _rv("fix", _f("major", "clip"), score=54, loop=3),
        }, "waived": []},
    }
    out = Q.classify_advisory_park(st, PROFILE)
    assert out["kind"] == "waive"
    assert len(out["waived"]) == 6
    assert all(f["severity"] in ("minor", "nit") for f in out["waived"])
    assert any("clip" in x["title"] for x in out["left_advisory"])
    assert not any("clip" in x["title"] for x in out["waived"])


def test_classify_conformance_skips_stored_waived_minors():
    detail = "3/3 implement loops used; the conformance review still asks for fixes: x"
    stored_id = f"{TEST}#0"
    minors = [_f("minor", f"n{i}") for i in range(7)]
    verdicts = {
        CONF: _rv("pass", score=95),
        TEST: _rv("fix", *minors, score=72),
        ADV: _rv("pass", score=90),
    }
    st = {
        "park": {"reason": "loop_exhausted", "detail": detail},
        "last_review": {
            "verdicts": verdicts,
            "waived": [{
                "id": stored_id, "personas": [TEST], "severity": "minor", "title": "n0",
                "detail": None, "files": ["a.py"], "ac": None, "category": None,
                "reason": "earlier waive",
            }],
        },
    }
    out = Q.classify_advisory_park(st, PROFILE)
    assert out["kind"] == "waive" and out["target"] == "CLOSING"
    waived_ids = {f["id"] for f in out["waived"]}
    assert stored_id not in waived_ids
    assert waived_ids == {f"{TEST}#{i}" for i in range(1, 7)}


_OTHER_PARKS = [
    ("loop_exhausted", "3/3 implement loops used; still failing gates: pytest"),
    ("cost_cap", "cap hit; the conformance review still asks for fixes"),
    ("spec_review_exhausted", "the spec reviewer failed 3 times"),
]


@pytest.mark.parametrize("reason,detail", _OTHER_PARKS)
def test_classify_refuses_other_parks(reason, detail):
    st = {"park": {"reason": reason, "detail": detail},
          "last_review": {"verdicts": _score_only_fix_verdicts(), "waived": []}}
    review = {"verdict": "revise", "findings": [{"severity": "minor", "title": "n"}]}
    out = Q.classify_advisory_park(st, PROFILE, review)
    assert out["kind"] == "refuse" and out["message"] == "not an advisory-only review park"
    assert out["findings"] == []


@pytest.mark.parametrize("reason,detail", _OTHER_PARKS)
def test_waive_yes_refuses_other_parks(waiver_world, reason, detail):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    st = S.read_state(cfg, cid)
    st["park"] = {"reason": reason, "detail": detail, "resume_to": "IMPLEMENTING"}
    S.write_state(cfg, cid, st)
    spec_b = (worktree / spec_rel).read_bytes()
    head = _git(worktree, "rev-parse", "HEAD")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "not an advisory-only review park" in r.output
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert (worktree / spec_rel).read_bytes() == spec_b
    assert _git(worktree, "rev-parse", "HEAD") == head


def test_classify_lists_every_blocking_finding_and_no_minor():
    detail = "3/3 implement loops used; the conformance review still asks for fixes: x"
    st = {"park": {"reason": "loop_exhausted", "detail": detail},
          "last_review": {"verdicts": {
              CONF: _rv("fix", _f("must_fix", "a"), _f("minor", "m"), score=40),
              TEST: _rv("fix", _f("major", "b"), _f("nit", "n"), score=50),
              ADV: _rv("pass", score=95)}, "waived": []}}
    out = Q.classify_advisory_park(st, PROFILE)
    assert [f["title"] for f in out["findings"]] == ["a", "b"]


def test_classify_refuses_unknown_spec_review_verdict():
    st = {"park": {"reason": "spec_review_exhausted", "detail": Q._UNCHANGED_SPEC_REVIEW_DETAIL}}
    out = Q.classify_advisory_park(st, PROFILE, {"verdict": "accept", "findings": []})
    assert out["message"] == "not an advisory-only review park"


def test_classify_refuses_passing_triage_without_stored_waiver():
    detail = "3/3 implement loops used; the conformance review still asks for fixes: x"
    st = {"park": {"reason": "loop_exhausted", "detail": detail},
          "last_review": {"verdict": "pass", "waived": [],
                          "verdicts": {CONF: _rv("pass", score=95)}}}
    out = Q.classify_advisory_park(st, PROFILE)
    assert out["kind"] == "refuse" and out["message"] == "not an advisory-only review park"


def test_classify_unchanged_spec_review_waive():
    review = {"verdict": "revise", "findings": [{"severity": "minor", "title": "typos"}]}
    st = {"park": {"reason": "spec_review_exhausted",
                   "detail": Q._UNCHANGED_SPEC_REVIEW_DETAIL}}
    out = Q.classify_advisory_park(st, PROFILE, review)
    assert out["kind"] == "waive" and out["target"] == "IMPLEMENTING"
    assert out["waived"][0]["id"] == "spec_reviewer#0"


def test_classify_spec_review_refuses_major_must_fix():
    review = {"verdict": "revise", "findings": [
        {"severity": "major", "title": "big"},
        {"severity": "must_fix", "title": "critical"},
    ]}
    st = {"park": {"reason": "spec_review_exhausted", "detail": Q._UNCHANGED_SPEC_REVIEW_DETAIL}}
    out = Q.classify_advisory_park(st, PROFILE, review)
    assert out["message"] == "unresolved major or must_fix findings"
    assert {f["id"] for f in out["findings"]} == {"spec_reviewer#0", "spec_reviewer#1"}


def test_classify_spec_review_unknown_severity_counts_minor():
    review = {"verdict": "revise", "findings": [{"severity": "weird", "title": "x"}]}
    st = {"park": {"reason": "spec_review_exhausted", "detail": Q._UNCHANGED_SPEC_REVIEW_DETAIL}}
    out = Q.classify_advisory_park(st, PROFILE, review)
    assert out["kind"] == "waive" and out["waived"][0]["severity"] == "minor"


@pytest.fixture
def waiver_world(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, extra_fm="kind: feature\n")
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    cid = added(cfg, monkeypatch)
    Q.tick(cfg)                                              # OPENING: creates the worktree
    st = S.read_state(cfg, cid)
    worktree = st["repo"]["worktree"]
    spec_rel = st["spec"]["rel_path"]
    cap = 10.0
    detail = "3/3 implement loops used; the conformance review still asks for fixes: fix nit"
    st.update(state="PARKED", park={"reason": "loop_exhausted", "detail": detail,
                                      "resume_to": "IMPLEMENTING"},
              last_review={"score": 76, "verdict": "fix", "waived": [],
                           "verdicts": {k: {**v, "loop": 3}
                                        for k, v in _score_only_fix_verdicts().items()}},
              cost={**(st.get("cost") or {}), "cap_usd": cap})
    S.write_state(cfg, cid, st)
    return cfg, cid, Path(worktree), spec_rel, cap


def test_waive_dry_run_and_apply_conformance(waiver_world, monkeypatch):
    cfg, cid, worktree, spec_rel, cap = waiver_world
    spec_path = worktree / spec_rel
    _enrich_spec_for_waiver(worktree, spec_rel)
    _reviewed(cfg, cid)
    snap = S.campaign_dir(cfg, cid) / SPEC_AT_OPEN
    snap_before = snap.read_bytes() if snap.is_file() else None
    mails = []
    monkeypatch.setattr(MB, "send", lambda *a, **k: mails.append((a, k)))
    runner = CliRunner()
    spec_before = spec_path.read_bytes()
    head_before = _git(worktree, "rev-parse", "HEAD")
    state_before = S.read_state(cfg, cid)
    dry = runner.invoke(cli, ["queue", "waive-advisory", cid], env=_ENV(cfg))
    assert dry.exit_code == 0 and "waive" in dry.output.lower()
    assert spec_path.read_bytes() == spec_before
    assert _git(worktree, "rev-parse", "HEAD") == head_before
    assert S.read_state(cfg, cid) == state_before
    head = head_before
    yes = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert yes.exit_code == 0, yes.output
    new_head = _git(worktree, "rev-parse", "HEAD")
    assert new_head != head
    touched = _git(worktree, "diff-tree", "--no-commit-id", "--name-only", "-r", new_head).split()
    assert touched == [spec_rel]
    st = S.read_state(cfg, cid)
    assert st["state"] == "CLOSING"
    assert st["last_review"]["verdict"] == "pass" and st["last_review"]["score"] == 76
    assert st["last_review"]["findings"] == 0 and st["last_review"]["must_fix"] == 0
    st0 = state_before
    clf = Q.classify_advisory_park(st0, PROFILE)
    tri_map = Q._triage_field_map(st0, PROFILE)
    waived = [w for w in st["last_review"]["waived"] if w.get("reason") == _WAIVE_REASON]
    assert len(waived) == len(clf["waived"])
    for slim in clf["waived"]:
        full = next(w for w in waived if w["id"] == slim["id"])
        assert full["id"] == slim["id"] and full["severity"] == slim["severity"]
        assert full["title"] == slim["title"]
        assert full["reason"] == _WAIVE_REASON
        expect = tri_map[slim["id"]]
        assert full["personas"] == expect["personas"]
        assert full["files"] == expect["files"]
        assert full["detail"] == expect["detail"]
        assert full["ac"] == expect["ac"]
        assert full["category"] == expect["category"]
    spec_text = spec_path.read_text()
    _assert_waiver_placement(spec_text)
    assert spec_text.count("### As shipped") == 2
    for slim in clf["waived"]:
        assert f"- {slim['id']} {slim['severity']} {slim['title']}" in spec_text
    assert _waiver_bullet() in _git(worktree, "show", f"HEAD:{spec_rel}")
    msg = _last_commit_message(worktree)
    assert f"nw({cid}): waive advisory-only review findings" in msg
    assert _COMMIT_TRAILER in msg
    if snap_before is not None:
        assert snap.read_bytes() == snap_before
    assert not mails
    outcomes = [e for e in S.read_ledger(cfg, cid, types=["review_outcome"])
                if e.get("outcome") == "pass"]
    assert len(outcomes) == 1
    ro = outcomes[0]
    assert ro["major"] == 0 and ro["must_fix"] == 0 and ro["score"] == 76
    assert ro["pass_score"] == 80 and ro["loop"] == int((state_before.get("counters") or {}).get("loops") or 0)
    _assert_waive_resume_decision(cfg, cid, "parked.loop_exhausted")
    assert (st.get("cost") or {}).get("cap_usd") == cap
    assert not [e for e in ESC.list_all(cfg) if e.get("campaign") == cid]
    assert any(e.get("text") == _WAIVER_LEDGER_NOTE
               for e in S.read_ledger(cfg, cid, types=["note"]))
    head_after_first = new_head
    _forbid_classification(monkeypatch)
    again = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert again.exit_code == 0 and "already applied" in again.output
    dry_again = runner.invoke(cli, ["queue", "waive-advisory", cid], env=_ENV(cfg))
    assert dry_again.exit_code == 0 and "already applied" in dry_again.output
    assert _git(worktree, "rev-parse", "HEAD") == head_after_first
    assert spec_path.read_text().count(_WAIVER_SENTENCE) == 1


def test_waive_uncommitted_waiver_sentence_commits(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_path = worktree / spec_rel
    _enrich_spec_for_waiver(worktree, spec_rel)
    _reviewed(cfg, cid)
    head = _git(worktree, "rev-parse", "HEAD")
    st = S.read_state(cfg, cid)
    clf = Q.classify_advisory_park(st, PROFILE)
    before = spec_path.read_text()
    spec_path.write_text(Q._spec_text_with_waiver(spec_path.read_text(), "conductor",
                                                  clf["waived"], clf.get("left_advisory")))
    runner = CliRunner()
    r = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    assert _git(worktree, "rev-parse", "HEAD") != head
    assert _waiver_bullet() in _git(worktree, "show", f"HEAD:{spec_rel}")
    text = spec_path.read_text()
    _assert_waiver_placement(text)
    assert text.count("### As shipped") == 2
    assert _PRIOR_AS_SHIPPED in text
    st = S.read_state(cfg, cid)
    assert st["state"] == "CLOSING"
    assert before.count(_waiver_bullet()) == 0


def test_waive_conformance_resume_failure_retry(waiver_world, monkeypatch):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    _enrich_spec_for_waiver(worktree, spec_rel)
    _reviewed(cfg, cid)
    real = Q.apply_resume
    calls = {"n": 0}

    def flaky(cfg, plan, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("resume failed")
        return real(cfg, plan, **kw)

    monkeypatch.setattr(Q, "apply_resume", flaky)
    runner = CliRunner()
    r1 = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r1.exit_code != 0
    st_fail = S.read_state(cfg, cid)
    assert st_fail["state"] == "PARKED"
    assert st_fail["last_review"]["verdict"] == "fix"
    assert not [w for w in st_fail["last_review"].get("waived") or []
                if w.get("reason") == _WAIVE_REASON]
    waiver_head = _git(worktree, "rev-parse", "HEAD")
    assert _waiver_bullet() in (worktree / spec_rel).read_text()
    assert (worktree / spec_rel).read_text().count(_waiver_bullet()) == 1
    outcomes_before = len([e for e in S.read_ledger(cfg, cid, types=["review_outcome"])
                           if e.get("outcome") == "pass"])
    r2 = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r2.exit_code == 0, r2.output
    assert _git(worktree, "rev-parse", "HEAD") == waiver_head
    st = S.read_state(cfg, cid)
    assert st["state"] == "CLOSING"
    assert (worktree / spec_rel).read_text().count(_waiver_bullet()) == 1
    assert (worktree / spec_rel).read_text().count("### As shipped") == 2
    outcomes = [e for e in S.read_ledger(cfg, cid, types=["review_outcome"])
                if e.get("outcome") == "pass"]
    assert len(outcomes) == outcomes_before + 1
    assert st["last_review"]["score"] == 76


def test_waive_dirty_worktree(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_before = (worktree / spec_rel).read_bytes()
    (worktree / "extra.txt").write_text("dirty\n")
    runner = CliRunner()
    r = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "worktree is dirty" in r.output
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert (worktree / spec_rel).read_bytes() == spec_before


def _spec_review_parked(tmp_path, monkeypatch, findings):
    repo = make_repo(tmp_path)
    spec_path = repo / "docs/specs/0001-trivial.md"
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    write_review(cfg, spec_path, "SPEC-0001", verdict="revise", findings=findings)
    sha = SR.spec_sha256(spec_path)
    cid = added(cfg, monkeypatch)
    Q.tick(cfg)
    st = S.read_state(cfg, cid)
    worktree = Path(st["repo"]["worktree"])
    st.update(state="PARKED",
              park={"reason": "spec_review_exhausted",
                    "detail": Q._UNCHANGED_SPEC_REVIEW_DETAIL,
                    "resume_to": "SPEC_REVIEW"},
              spec_review={"sha": sha, "round": 1})
    S.write_state(cfg, cid, st)
    return cfg, cid, worktree, st["spec"]["rel_path"]


def _commit_reviewed_draft(cfg, cid, worktree, spec_rel):
    """Commit the spec as `draft` and make that text the reviewed one."""
    path = worktree / spec_rel
    path.write_text(path.read_text().replace("status: accepted", "status: draft", 1))
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "-m", "spec draft")
    st = S.read_state(cfg, cid)
    old = SR.load_review(cfg, st["spec"]["id"], st["spec_review"]["sha"])
    st["spec_review"]["sha"] = SR.spec_sha256(path)
    SR.save_review(cfg, {**old, "spec_sha256": st["spec_review"]["sha"]})
    S.write_state(cfg, cid, st)


def test_waive_spec_review_apply(tmp_path, monkeypatch):
    findings = [{"severity": "minor", "title": "nitpick"},
                {"severity": "nit", "title": "comma"}]
    cfg, cid, worktree, spec_rel = _spec_review_parked(tmp_path, monkeypatch, findings)
    spec_path = worktree / spec_rel
    mails = []
    monkeypatch.setattr(MB, "send", lambda *a, **k: mails.append((a, k)))
    st_brief = S.read_state(cfg, cid)
    st_brief["pending_brief"] = {
        "source": "spec_reviewer",
        "fix_brief": "DISTINCTIVE_WAIVE_SPEC_REVIEW_BRIEF",
        "must_fix": [{"title": "[minor] nitpick", "detail": "nitpick"}],
        "human_notes": [],
    }
    S.write_state(cfg, cid, st_brief)
    _commit_reviewed_draft(cfg, cid, worktree, spec_rel)
    head_before = _git(worktree, "rev-parse", "HEAD")
    assert "status: draft" in _git(worktree, "show", f"HEAD:{spec_rel}")
    st0 = S.read_state(cfg, cid)
    spec_id = st0["spec"]["id"]
    esc_before = {e["id"] for e in ESC.list_all(cfg) if e.get("campaign") == cid}
    runner = CliRunner()
    r = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    st = S.read_state(cfg, cid)
    assert st["state"] == "IMPLEMENTING"
    assert st.get("pending_brief") is None and st.get("park") is None
    text = spec_path.read_text()
    head_spec = _git(worktree, "show", f"HEAD:{spec_rel}")
    assert "status: accepted" in text and _waiver_bullet() in text
    for i, f in enumerate(findings):
        sev = f["severity"] if f["severity"] in ("must_fix", "major", "minor", "nit") else "minor"
        assert f"- spec_reviewer#{i} {sev} {f['title']}" in text
    accept_commit = _git(worktree, "rev-parse", "HEAD")
    assert accept_commit != head_before
    show = _git(worktree, "show", accept_commit, "--", spec_rel)
    assert "status: accepted" in show and _waiver_bullet() in show
    msg = _last_commit_message(worktree)
    assert f"accept {spec_id}" in msg and "(round 1)" in msg
    assert msg.strip().startswith("nw(")
    assert _COMMIT_TRAILER in msg
    assert not mails
    esc_after = {e["id"] for e in ESC.list_all(cfg) if e.get("campaign") == cid}
    assert esc_after == esc_before
    assert any(e.get("text") == _WAIVER_LEDGER_NOTE
               for e in S.read_ledger(cfg, cid, types=["note"]))
    again = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert again.exit_code == 0 and "already applied" in again.output
    snap = S.campaign_dir(cfg, cid) / SPEC_AT_OPEN
    snap_bytes = snap.read_bytes()
    assert snap.is_file() and snap_bytes.decode("utf-8").rstrip("\n") == head_spec.rstrip("\n")
    assert st["spec"]["sha256_at_open"] == hashlib.sha256(snap_bytes).hexdigest()
    spec_accepted = [e for e in S.read_ledger(cfg, cid) if e["type"] == "spec_accepted"]
    assert len(spec_accepted) == 1
    assert spec_accepted[0]["spec_id"] == spec_id and spec_accepted[0]["round"] == 1
    trans = [e for e in S.read_ledger(cfg, cid, types=["transition"])
             if e.get("from") == "PARKED" and e.get("to") in ("IMPLEMENTING", "WAITING")]
    assert trans and trans[-1]["reason"] == "spec_accepted"
    assert not list(S.runs_dir(cfg, cid).glob("*spec_reviewer*"))
    _assert_waive_resume_decision(cfg, cid, "parked.spec_review_exhausted")


def test_waive_spec_review_retry_after_accept_commit(tmp_path, monkeypatch):
    cfg, cid, worktree, spec_rel = _spec_review_parked(
        tmp_path, monkeypatch, [{"severity": "minor", "title": "nit"}])
    real_finish = Q._waive_spec_review_finish
    real_accept = Q._commit_accept
    accept_calls = []

    def track_accept(*a, **k):
        accept_calls.append(1)
        return real_accept(*a, **k)

    calls = {"n": 0}

    def flaky_finish(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("transition failed")
        return real_finish(*a, **kw)

    monkeypatch.setattr(Q, "_commit_accept", track_accept)
    monkeypatch.setattr(Q, "_waive_spec_review_finish", flaky_finish)
    runner = CliRunner()
    r1 = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r1.exit_code != 0
    st = S.read_state(cfg, cid)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "spec_review_exhausted"
    accept_head = _git(worktree, "rev-parse", "HEAD")
    assert "status: accepted" in _git(worktree, "show", f"HEAD:{spec_rel}")
    r2 = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r2.exit_code == 0, r2.output
    assert _git(worktree, "rev-parse", "HEAD") == accept_head
    assert len(accept_calls) == 1
    assert len([e for e in S.read_ledger(cfg, cid, types=["commit"])
                if "accept" in json.dumps(e).lower()]) == 1
    st = S.read_state(cfg, cid)
    assert st["state"] == "IMPLEMENTING"
    assert st.get("park") is None and st.get("pending_brief") is None
    assert (worktree / spec_rel).read_text().count(_waiver_bullet()) == 1
    snap = S.campaign_dir(cfg, cid) / SPEC_AT_OPEN
    head_spec = _git(worktree, "show", f"HEAD:{spec_rel}")
    snap_bytes = snap.read_bytes()
    assert snap_bytes.decode("utf-8").rstrip("\n") == head_spec.rstrip("\n")
    assert st["spec"]["sha256_at_open"] == hashlib.sha256(snap_bytes).hexdigest()
    spec_accepted = [e for e in S.read_ledger(cfg, cid) if e["type"] == "spec_accepted"]
    assert len(spec_accepted) == 1
    assert spec_accepted[0]["spec_id"] == st["spec"]["id"]
    assert spec_accepted[0]["round"] == 1
    trans = [e for e in S.read_ledger(cfg, cid, types=["transition"])
             if e.get("from") == "PARKED" and e.get("to") in ("IMPLEMENTING", "WAITING")]
    assert trans and trans[-1]["reason"] == "spec_accepted"
    _assert_waive_resume_decision(cfg, cid, "parked.spec_review_exhausted")


def _forbid_classification(monkeypatch):
    def forbidden(*_a, **_k):
        raise AssertionError("classified a campaign that is not PARKED")

    monkeypatch.setattr(Q, "classify_advisory_park", forbidden)
    monkeypatch.setattr(SR, "load_review", forbidden)


def test_waive_not_parked_without_note(waiver_world, monkeypatch):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    _forbid_classification(monkeypatch)
    runner = CliRunner()
    env = _ENV(cfg)
    spec_b = (worktree / spec_rel).read_bytes()
    head = _git(worktree, "rev-parse", "HEAD")
    st = S.read_state(cfg, cid)
    st["state"] = "IMPLEMENTING"
    S.write_state(cfg, cid, st)
    r = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=env)
    assert r.exit_code != 0 and "not an advisory-only review park" in r.output
    assert (worktree / spec_rel).read_bytes() == spec_b
    assert _git(worktree, "rev-parse", "HEAD") == head


def test_waive_failed_commit_leaves_parked_and_spec_at_head(waiver_world, monkeypatch):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    head = _git(worktree, "rev-parse", "HEAD")

    def boom(*_a, **_k):
        raise ValueError("commit failed")

    monkeypatch.setattr(SW, "commit_staged", boom)
    runner = CliRunner()
    r = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert _git(worktree, "rev-parse", "HEAD") == head
    assert _waiver_bullet() not in (worktree / spec_rel).read_text()


def test_classify_spec_review_split_refuse():
    review = {"verdict": "split", "findings": []}
    st = {"park": {"reason": "spec_review_exhausted", "detail": Q._UNCHANGED_SPEC_REVIEW_DETAIL}}
    out = Q.classify_advisory_park(st, PROFILE, review)
    assert out["message"] == "spec review verdict is split"


def test_waive_refuse_dry_run_exit_1(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_b = (worktree / spec_rel).read_bytes()
    head = _git(worktree, "rev-parse", "HEAD")
    st = S.read_state(cfg, cid)
    st["last_review"]["verdicts"][CONF] = _rv("fix", _f("major", "no waiving"), score=70, loop=3)
    S.write_state(cfg, cid, st)
    state_b = S.read_state(cfg, cid)
    runner = CliRunner()
    r = runner.invoke(cli, ["queue", "waive-advisory", cid], env=_ENV(cfg))
    assert r.exit_code != 0 and "unresolved major" in r.output
    assert "no waiving" in r.output and f"{CONF}#0" in r.output
    assert (worktree / spec_rel).read_bytes() == spec_b
    assert _git(worktree, "rev-parse", "HEAD") == head
    assert S.read_state(cfg, cid) == state_b


def test_waiver_title_newline_flattened(tmp_path):
    title = "nit\n## Goals\ninjected"
    text = Q._waiver_subsection_text("conductor", [{"id": "x#0", "severity": "minor", "title": title}],
                                      [])
    assert "## Goals" not in text
    assert "nit" in text and "injected" in text


def test_waive_conformance_demoted_adversarial_apply(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    st = S.read_state(cfg, cid)
    st["counters"] = {**(st.get("counters") or {}), "loops": 2}
    minors = [_f("minor", f"n{i}") for i in range(6)]
    st["last_review"]["verdicts"] = {
        CONF: _rv("pass", score=95, loop=3),
        TEST: _rv("fix", *minors, score=76, loop=3),
        ADV: _rv("fix", _f("major", "clip"), score=54, loop=3),
    }
    hw, at = Q.human_overrides_of(st)
    tri = Q.triage_reviews(st["last_review"]["verdicts"], PROFILE, [], hw, at)
    st["last_review"]["advisory"] = tri["advisory"]
    S.write_state(cfg, cid, st)
    clf = Q.classify_advisory_park(S.read_state(cfg, cid), PROFILE)
    assert clf["kind"] == "waive" and clf["left_advisory"]
    runner = CliRunner()
    r = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    spec_text = (worktree / spec_rel).read_text()
    assert "left advisory (follow-up):" in spec_text and "clip" in spec_text
    st = S.read_state(cfg, cid)
    waived = [w for w in st["last_review"]["waived"] if w.get("reason") == _WAIVE_REASON]
    assert len(waived) == 6
    assert all(w["severity"] in ("minor", "nit") for w in waived)
    waived_ids = {w["id"] for w in st["last_review"]["waived"]}
    assert f"{ADV}#0" not in waived_ids
    adv_ids = {f["id"] for f in st["last_review"].get("advisory") or []}
    assert f"{ADV}#0" in adv_ids
    assert f"- left advisory (follow-up): {ADV}#0 major clip" in spec_text
    assert st["last_review"]["verdict"] == "pass"
    outcomes = [e for e in S.read_ledger(cfg, cid, types=["review_outcome"])
                if e.get("outcome") == "pass"]
    assert len(outcomes) == 1
    ro = outcomes[0]
    # the demoted major is counted as `_route_reviews` counts it: cost_policy.converging reads it
    assert ro["major"] == 1 and ro["must_fix"] == 0 and ro["loop"] == 2
    converging, why = CPOL.converging(st, S.read_ledger(cfg, cid), cfg)
    assert converging is False and "1 major" in why
    assert ro["score"] == st["last_review"]["score"]


def test_waive_refuse_conformance_no_verdicts(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    st = S.read_state(cfg, cid)
    st["last_review"] = {"score": 76, "verdict": "fix", "waived": [], "verdicts": {}}
    S.write_state(cfg, cid, st)
    spec_b = (worktree / spec_rel).read_bytes()
    head = _git(worktree, "rev-parse", "HEAD")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "not an advisory-only review park" in r.output
    assert (worktree / spec_rel).read_bytes() == spec_b
    assert _git(worktree, "rev-parse", "HEAD") == head


def test_waive_refuse_missing_spec_review(tmp_path, monkeypatch):
    cfg, cid, worktree, spec_rel = _spec_review_parked(
        tmp_path, monkeypatch, [{"severity": "minor", "title": "n"}])
    st = S.read_state(cfg, cid)
    st["spec_review"] = {"sha": "deadbeef", "round": 1}
    S.write_state(cfg, cid, st)
    spec_b = (worktree / spec_rel).read_bytes()
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "not an advisory-only review park" in r.output
    assert (worktree / spec_rel).read_bytes() == spec_b


def test_waive_human_override_list_shape_ignored_still_blocks(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    st = S.read_state(cfg, cid)
    st["last_review"]["verdicts"][CONF] = _rv(
        "fix", _f("major", "blocked"), score=70, loop=3)
    st["human_overrides"] = [{"id": f"{CONF}#0", "waive": True}]
    S.write_state(cfg, cid, st)
    spec_b = (worktree / spec_rel).read_bytes()
    head = _git(worktree, "rev-parse", "HEAD")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "unresolved major" in r.output
    assert (worktree / spec_rel).read_bytes() == spec_b
    assert _git(worktree, "rev-parse", "HEAD") == head


def test_classify_human_override_waive_dict_removes_major():
    detail = "3/3 implement loops used; the conformance review still asks for fixes: x"
    minors = [_f("minor", f"n{i}") for i in range(6)]
    major = _f("major", "blocker")
    st = {
        "park": {"reason": "loop_exhausted", "detail": detail},
        "last_review": {"verdicts": {
            CONF: _rv("pass", score=95),
            TEST: _rv("fix", major, *minors, score=76),
            ADV: _rv("pass", score=90),
        }, "waived": []},
        "human_overrides": {"waive": [{"id": f"{TEST}#0", "title": "blocker"}]},
    }
    out = Q.classify_advisory_park(st, PROFILE)
    assert out["kind"] == "waive"
    assert out["target"] == "CLOSING"


def test_classify_human_attest_prevents_synthetic_ac_major():
    detail = "3/3 implement loops used; the conformance review still asks for fixes: x"
    minors = [_f("minor", f"n{i}") for i in range(6)]
    st = {
        "park": {"reason": "loop_exhausted", "detail": detail},
        "last_review": {"verdicts": {
            CONF: _rv("pass", *minors,
                      ac_assessment=[{"ac": "AC one", "met": False}], score=76),
            TEST: _rv("pass", score=90),
            ADV: _rv("pass", score=95),
        }, "waived": []},
        "human_overrides": {"attest": [{"ac": "AC one"}]},
    }
    out = Q.classify_advisory_park(st, PROFILE)
    assert out["kind"] == "waive"
    assert out["target"] == "CLOSING"
    assert not any(f["id"].endswith("ac0") for f in out.get("findings") or [])


def test_waive_spec_dirty_human_edit_refused(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_path = worktree / spec_rel
    spec_path.write_text(spec_path.read_text().replace("status: accepted", "status: draft", 1))
    spec_b = spec_path.read_bytes()
    head = _git(worktree, "rev-parse", "HEAD")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "worktree is dirty" in r.output
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert _git(worktree, "rev-parse", "HEAD") == head
    assert spec_path.read_bytes() == spec_b


def test_waive_spec_review_commit_accept_failure(tmp_path, monkeypatch):
    cfg, cid, worktree, spec_rel = _spec_review_parked(
        tmp_path, monkeypatch, [{"severity": "minor", "title": "n"}])

    def boom(*_a, **_k):
        raise ValueError("SPEC-0540 accept boom")

    monkeypatch.setattr(Q, "_commit_accept", boom)
    head = _git(worktree, "rev-parse", "HEAD")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0
    assert "SPEC-0540 accept boom" in r.output
    assert "accept failed" not in r.output
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert _git(worktree, "rev-parse", "HEAD") == head
    assert _waiver_bullet() not in (worktree / spec_rel).read_text()


def test_waive_crlf_spec_preserves_line_endings(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_path = worktree / spec_rel
    _enrich_spec_for_waiver(worktree, spec_rel)
    lf = spec_path.read_bytes()
    spec_path.write_bytes(lf.replace(b"\n", b"\r\n"))
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "-m", "crlf spec")
    _reviewed(cfg, cid)
    before = spec_path.read_bytes()
    assert b"\r\n" in before and b"\n" not in before.replace(b"\r\n", b"")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    after = spec_path.read_bytes()
    assert b"\r\n" in after and b"\n" not in after.replace(b"\r\n", b"")
    clock = b"## Clock Log"
    assert after[:after.index(clock)].startswith(before[:before.index(clock)])
    assert _waiver_bullet().encode() in after


def test_spec_has_waiver_sentence_requires_bullet_line():
    quoted = f"\nDesign quotes `{_WAIVER_SENTENCE}` here.\n"
    assert not Q._spec_waiver_author(quoted)
    assert not Q._spec_waiver_author(f"{_waiver_bullet()}\n")
    shipped = f"### As shipped\n\n{_waiver_bullet()}\n"
    assert Q._spec_waiver_author(shipped)
    fenced = f"```markdown\n{_waiver_bullet()}\n```\n"
    assert not Q._spec_waiver_author(fenced)


def test_waive_quoted_waiver_text_in_spec_still_appends_bullet(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_path = worktree / spec_rel
    spec_path.write_text(spec_path.read_text().rstrip() + f"\n\n`{_WAIVER_SENTENCE}`\n")
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "-m", "quote waiver in prose")
    _reviewed(cfg, cid)
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    text = spec_path.read_text()
    assert text.count(_waiver_bullet()) == 1
    assert _waiver_bullet() in text


def test_waive_design_fence_still_appends_finding_bullets(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_path = worktree / spec_rel
    clf = Q.classify_advisory_park(S.read_state(cfg, cid), PROFILE)
    fence = (
        "\n## Design (example)\n\n```markdown\n### As shipped\n\n"
        f"{_waiver_bullet()}\n```\n"
    )
    spec_path.write_text(spec_path.read_text().rstrip() + fence)
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "-m", "design fence example")
    _reviewed(cfg, cid)
    runner = CliRunner()
    r = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    text = spec_path.read_text()
    assert _waiver_bullet() in text
    for slim in clf["waived"]:
        assert f"- {slim['id']} {slim['severity']} {slim['title']}" in text
    before_as = text.count("### As shipped")
    again = runner.invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert again.exit_code == 0 and "already applied" in again.output
    assert spec_path.read_text().count("### As shipped") == before_as


def test_waive_spec_review_accept_changed_nothing_stays_parked(tmp_path, monkeypatch):
    cfg, cid, worktree, spec_rel = _spec_review_parked(
        tmp_path, monkeypatch, [{"severity": "minor", "title": "n"}])

    def accept_changed_nothing(*_a, **_k):
        _git(worktree, "reset", "--hard", "HEAD")
        raise ValueError("the accept changed nothing")

    monkeypatch.setattr(Q, "_commit_accept", accept_changed_nothing)
    head_spec = _git(worktree, "show", f"HEAD:{spec_rel}")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert (worktree / spec_rel).read_text().rstrip("\n") == head_spec.rstrip("\n")
    assert _waiver_bullet() not in (worktree / spec_rel).read_text()
    assert not any(e.get("text") == _WAIVER_LEDGER_NOTE
                   for e in S.read_ledger(cfg, cid, types=["note"]))
    assert not any(e["type"] == "spec_accepted" for e in S.read_ledger(cfg, cid))


def test_waive_dirty_staged_spec_index_skew(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_path = worktree / spec_rel
    before = spec_path.read_bytes()
    head = _git(worktree, "rev-parse", "HEAD")
    staged = spec_path.read_text() + "\n# index-only\n"
    spec_path.write_text(staged)
    _git(worktree, "add", spec_rel)
    spec_path.write_bytes(before)
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "worktree is dirty" in r.output
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert spec_path.read_bytes() == before
    assert _git(worktree, "rev-parse", "HEAD") == head


def test_waive_dirty_quoted_rename_other_path(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    old, new = '"old name".txt', '"new name".txt'
    (worktree / old).write_text("x\n")
    _git(worktree, "add", old)
    _git(worktree, "commit", "-q", "-m", "quoted path")
    _reviewed(cfg, cid)
    _git(worktree, "mv", old, new)
    spec_before = (worktree / spec_rel).read_bytes()
    head = _git(worktree, "rev-parse", "HEAD")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "worktree is dirty" in r.output
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert (worktree / spec_rel).read_bytes() == spec_before
    assert _git(worktree, "rev-parse", "HEAD") == head


def test_waive_dirty_status_porcelain_failure(waiver_world, monkeypatch):
    cfg, cid, worktree, spec_rel, _ = waiver_world

    def boom(*_a, **_k):
        raise G.GitError(["status"], 128, "failed")

    monkeypatch.setattr(G, "status_porcelain_paths", boom)
    spec_before = (worktree / spec_rel).read_bytes()
    head = _git(worktree, "rev-parse", "HEAD")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "worktree is dirty" in r.output
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert (worktree / spec_rel).read_bytes() == spec_before
    assert _git(worktree, "rev-parse", "HEAD") == head


def test_waive_by_steward(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    steward_bullet = _waiver_bullet("steward:Meta-Tools")
    r = CliRunner().invoke(
        cli, ["queue", "waive-advisory", cid, "--by", "steward:Meta-Tools", "--yes"],
        env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    text = (worktree / spec_rel).read_text()
    assert steward_bullet in text
    assert _waiver_bullet("conductor") not in text
    assert text.count(steward_bullet) == 1
    assert "## Clock Log" not in text
    tail = text[text.index("### As shipped"):]
    assert tail.startswith(f"### As shipped\n\n{steward_bullet}\n")
    assert all(ln.startswith("- ") for ln in tail.splitlines()[2:])
    _assert_waive_resume_decision(cfg, cid, "parked.loop_exhausted", by="steward:Meta-Tools")


def test_waiver_long_title_not_truncated(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    long_title = (
        "minor polish on error strings and ledger copy for the advisory waiver path "
        "across conformance and spec review parks"
    )
    assert len(long_title) > 80
    st = S.read_state(cfg, cid)
    minors = [_f("minor", long_title if i == 0 else f"n{i}") for i in range(6)]
    st["last_review"]["verdicts"] = {
        CONF: _rv("pass", score=95),
        TEST: _rv("fix", *minors, score=76),
        ADV: _rv("pass", score=90),
    }
    S.write_state(cfg, cid, st)
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    text = (worktree / spec_rel).read_text()
    assert f"- {TEST}#0 minor {long_title}" in text
    assert "…" not in text.split(f"- {TEST}#0 minor {long_title}")[1].split("\n", 1)[0]


def test_waive_conformance_pass_score_from_profile(waiver_world, monkeypatch):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    _enrich_spec_for_waiver(worktree, spec_rel)
    _reviewed(cfg, cid)
    _ps, weights = Q.review_params(PROFILE)
    monkeypatch.setattr(Q, "review_params", lambda _profile: (85, weights))
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    ro = [e for e in S.read_ledger(cfg, cid, types=["review_outcome"]) if e.get("outcome") == "pass"]
    assert len(ro) == 1 and ro[0]["pass_score"] == 85
    assert S.read_state(cfg, cid)["state"] == "CLOSING"


def test_waive_spec_review_round_from_state(tmp_path, monkeypatch):
    cfg, cid, worktree, spec_rel = _spec_review_parked(
        tmp_path, monkeypatch, [{"severity": "minor", "title": "nit"}])
    st = S.read_state(cfg, cid)
    st["spec_review"]["round"] = 4
    S.write_state(cfg, cid, st)
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    accepted = [e for e in S.read_ledger(cfg, cid) if e["type"] == "spec_accepted"]
    assert len(accepted) == 1 and accepted[0]["round"] == 4
    assert "(round 4)" in _last_commit_message(worktree)


def test_waive_spec_clock_logistics_prefix_does_not_split(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_path = worktree / spec_rel
    body = spec_path.read_text().rstrip() + "\n\n## Clock Logistics\n\n- time note\n"
    spec_path.write_text(body)
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "-m", "clock logistics heading")
    _reviewed(cfg, cid)
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    text = spec_path.read_text()
    logistics = text.find("## Clock Logistics")
    clock = _clock_log_index(text)
    waiver = text.find(_waiver_bullet())
    assert logistics < waiver < clock


def test_waive_spec_symlink_refuses(waiver_world, tmp_path):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_path = worktree / spec_rel
    outside = tmp_path / "outside-spec.md"
    outside.write_text(spec_path.read_text(), encoding="utf-8")
    spec_path.unlink()
    os.symlink(outside, spec_path)
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "-m", "spec symlink")
    _reviewed(cfg, cid)
    outside_before = outside.read_text(encoding="utf-8")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "worktree is dirty" in r.output
    assert outside.read_text(encoding="utf-8") == outside_before
    assert _waiver_bullet() not in outside.read_text(encoding="utf-8")
    assert S.read_state(cfg, cid)["state"] == "PARKED"


def test_waive_skip_worktree_hidden_edit_refuses(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_path = worktree / spec_rel
    head = _git(worktree, "rev-parse", "HEAD")
    _git(worktree, "update-index", "--skip-worktree", spec_rel)
    spec_path.write_text(spec_path.read_text() + "\n# hidden edit\n")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "worktree is dirty" in r.output
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert _git(worktree, "rev-parse", "HEAD") == head
    assert _waiver_bullet() not in spec_path.read_text()


def test_waive_refuse_json_stdout_is_one_document(waiver_world):
    cfg, cid, _, _, _ = waiver_world
    st = S.read_state(cfg, cid)
    st["last_review"]["verdicts"][CONF] = _rv("fix", _f("major", "block"), score=70, loop=3)
    S.write_state(cfg, cid, st)
    for extra in ([], ["--yes"]):
        r = CliRunner().invoke(
            cli, ["queue", "waive-advisory", cid, "--json", *extra], env=_ENV(cfg))
        assert r.exit_code != 0
        payload = json.loads(r.stdout)
        assert payload["schema"] == "nw.queue.waive_advisory.v1" and payload["written"] is False
        assert payload["classification"]["kind"] == "refuse"


@pytest.mark.parametrize("target,park", [("CLOSING", "conformance"), ("IMPLEMENTING", "spec")])
def test_waive_full_slot_waits(request, tmp_path, monkeypatch, target, park):
    if park == "conformance":
        cfg, cid = request.getfixturevalue("waiver_world")[:2]
    else:
        cfg, cid = _spec_review_parked(
            tmp_path, monkeypatch, [{"severity": "minor", "title": "n"}])[:2]
    monkeypatch.setattr(Q, "slots_for", lambda _cfg: 0)
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    st = S.read_state(cfg, cid)
    if target == "CLOSING":                     # SPEC-0772: it needs no slot, so it goes on
        assert st["state"] == "CLOSING" and "slot" not in st and "slot_wait" not in st
    else:
        assert st["state"] == "WAITING" and st["waiting"]["resume_to"] == target


def test_waive_after_crash_between_verdict_and_resume(waiver_world, monkeypatch):
    cfg, cid, worktree, spec_rel, _ = waiver_world

    class Killed(BaseException):
        pass

    def killed(*_a, **_k):
        raise Killed()

    real = Q.apply_resume
    monkeypatch.setattr(Q, "apply_resume", killed)
    with pytest.raises(Killed):
        Q.apply_waive_advisory(cfg, cid)
    st = S.read_state(cfg, cid)
    assert st["state"] == "PARKED" and st["last_review"]["verdict"] == "pass"
    head = _git(worktree, "rev-parse", "HEAD")
    monkeypatch.setattr(Q, "apply_resume", real)
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    assert S.read_state(cfg, cid)["state"] == "CLOSING"
    assert _git(worktree, "rev-parse", "HEAD") == head
    assert (worktree / spec_rel).read_text().count(_waiver_bullet()) == 1


def test_waive_duplicate_run_waits_and_records_one_decision(waiver_world, monkeypatch):
    cfg, cid, _, _, _ = waiver_world
    real = Q.apply_resume
    second, blocked = [], []
    other = threading.Thread(target=lambda: second.append(Q.apply_waive_advisory(cfg, cid)))

    def resume_with_a_duplicate(*a, **kw):
        other.start()
        other.join(0.3)
        assert other.is_alive()
        blocked.append(True)
        return real(*a, **kw)

    monkeypatch.setattr(Q, "apply_resume", resume_with_a_duplicate)
    Q.apply_waive_advisory(cfg, cid)
    waits.join(other)
    assert blocked == [True]
    assert [o["kind"] for o in second] == ["already_applied"]
    assert len([d for d in DEC.read(cfg, campaign=cid) if d.get("kind") == "resume"]) == 1


def test_waive_conformance_after_earlier_waiver_appends_its_own_findings(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_path = worktree / spec_rel
    earlier = [{"id": "spec_reviewer#0", "severity": "minor", "title": "older"}]
    spec_path.write_text(Q._spec_text_with_waiver(spec_path.read_text(), "conductor", earlier, []))
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "-m", "earlier spec-review waiver")
    _reviewed(cfg, cid)
    head = _git(worktree, "rev-parse", "HEAD")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    assert _git(worktree, "rev-parse", "HEAD") != head
    text = spec_path.read_text()
    assert text.count("### As shipped") == 2 and text.count(_waiver_bullet()) == 2
    assert "- spec_reviewer#0 minor older" in text and f"- {TEST}#0 minor n0" in text


def test_waiver_spec_write_is_atomic(tmp_path, monkeypatch):
    spec = tmp_path / "spec.md"
    spec.write_bytes(b"before\n")
    spec.chmod(0o640)

    def full(_fd):
        raise OSError("No space left on device")

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", full)
        assert "No space" in Q._write_worktree_spec_bytes(tmp_path, "spec.md", b"after\n")
    assert spec.read_bytes() == b"before\n"
    assert [p.name for p in tmp_path.iterdir()] == ["spec.md"]
    assert Q._write_worktree_spec_bytes(tmp_path, "spec.md", b"after\n") is None
    assert spec.read_bytes() == b"after\n" and spec.stat().st_mode & 0o777 == 0o640


def test_waive_spec_write_failure_is_reported_as_such(waiver_world, monkeypatch):
    cfg, cid, _, _, _ = waiver_world
    monkeypatch.setattr(Q, "_write_worktree_spec_bytes", lambda *_a: "disk full")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "spec write failed: disk full" in r.output
    assert S.read_state(cfg, cid)["state"] == "PARKED"


def test_waive_spec_review_dry_run_and_dirty_tree(tmp_path, monkeypatch):
    cfg, cid, worktree, spec_rel = _spec_review_parked(
        tmp_path, monkeypatch, [{"severity": "minor", "title": "n"}])
    spec_b = (worktree / spec_rel).read_bytes()
    head = _git(worktree, "rev-parse", "HEAD")
    state = S.read_state(cfg, cid)
    dry = CliRunner().invoke(cli, ["queue", "waive-advisory", cid], env=_ENV(cfg))
    assert dry.exit_code == 0 and S.read_state(cfg, cid) == state
    (worktree / "extra.txt").write_text("dirty\n")
    _git(worktree, "add", "extra.txt")
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code != 0 and "worktree is dirty" in r.output
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert (worktree / spec_rel).read_bytes() == spec_b
    assert _git(worktree, "rev-parse", "HEAD") == head


def test_waive_spec_review_uncommitted_waiver_on_draft(tmp_path, monkeypatch):
    cfg, cid, worktree, spec_rel = _spec_review_parked(
        tmp_path, monkeypatch, [{"severity": "minor", "title": "n"}])
    spec_path = worktree / spec_rel
    _commit_reviewed_draft(cfg, cid, worktree, spec_rel)
    spec_path.write_text(Q._spec_text_with_waiver(
        spec_path.read_text(), "conductor",
        [{"id": "spec_reviewer#0", "severity": "minor", "title": "n"}], []))
    r = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    head_spec = _git(worktree, "show", f"HEAD:{spec_rel}")
    assert "status: accepted" in head_spec and head_spec.count(_waiver_bullet()) == 1
    assert S.read_state(cfg, cid)["state"] == "IMPLEMENTING"


# ---- triage rules that landed after the first version (SPEC-0553, 0554, 0555, 0597) ----------

_LOOP_DETAIL = "3/3 implement loops used; the conformance review still asks for fixes: x"


def _parked_with(verdicts, **extra):
    return {"park": {"reason": "loop_exhausted", "detail": _LOOP_DETAIL},
            "last_review": {"verdicts": verdicts, "waived": []}, **extra}


def test_all_pass_minors_below_pass_score_park_then_classify_as_waive():
    """The park this spec exists for: nobody asks for a fix, the summed minors miss the score."""
    verdicts = {CONF: _rv("pass", *[_f("minor", f"c{i}") for i in range(3)]),
                TEST: _rv("pass", *[_f("minor", f"t{i}") for i in range(3)]),
                ADV: _rv("pass")}
    step = Q.decide_reviews({"counters": {"loops": 3}}, PROFILE, verdicts)
    assert (step.kind, step.reason) == ("park", "loop_exhausted")
    assert step.combined["triage"]["score_only"] and step.combined["triage"]["score"] == 76
    # the one automatic resume does not fire: no round had a must-fix
    assert not Q._maybe_loop_auto_resume(
        {}, {"must_fix_baseline": []}, step.combined["brief"]["must_fix"])
    st = _parked_with(verdicts)
    st["park"]["detail"] = step.detail
    out = Q.classify_advisory_park(st, PROFILE)
    assert out["kind"] == "waive" and out["target"] == "CLOSING" and len(out["waived"]) == 6


def test_classify_uses_the_collated_scopes():
    verdicts = {CONF: _rv("pass"), ADV: _rv("pass"),
                TEST: _rv("fix", _f("major", "elsewhere"), *[_f("minor", f"n{i}") for i in range(6)])}
    for p, v in verdicts.items():
        v["run"] = f"001-{p}"
    st = _parked_with(verdicts, lean={"packet": True, "collator": True})
    assert Q.classify_advisory_park(st, PROFILE)["message"] == \
        "unresolved major or must_fix findings"
    st["last_review"]["collation"] = {"runs": {p: v["run"] for p, v in verdicts.items()},
                                      "status": "done", "scopes": {f"{TEST}#0": ["out", "none"]}}
    out = Q.classify_advisory_park(st, PROFILE)
    assert out["kind"] == "waive"
    assert {f["id"] for f in out["waived"]} == {f"{TEST}#{i}" for i in range(1, 7)}


def test_classify_leaves_delta_demoted_findings_advisory():
    verdicts = {CONF: _rv("pass"), ADV: _rv("pass"),
                TEST: _rv("fix", dict(_f("minor", "outside"), demoted=True),
                          *[_f("minor", f"n{i}") for i in range(6)])}
    out = Q.classify_advisory_park(_parked_with(verdicts), PROFILE)
    assert out["kind"] == "waive"
    assert [f["id"] for f in out["left_advisory"]] == [f"{TEST}#0"]
    assert f"{TEST}#0" not in {f["id"] for f in out["waived"]} and len(out["waived"]) == 6


@pytest.mark.parametrize("persona", [CONF, TEST, ADV])
@pytest.mark.parametrize("category", sorted(SECURITY_CATEGORIES))
def test_classify_refuses_a_security_finding_from_every_reviewer(persona, category):
    for sev in ("major", "must_fix"):
        for verdict in ("pass", "fix"):
            for marks in ({}, {"demoted": True}, {"scope": "out"}):
                verdicts = {p: _rv("pass") for p in (CONF, TEST, ADV)}
                verdicts[persona] = _rv(verdict, dict(_f(sev, "hole"), category=category, **marks))
                out = Q.classify_advisory_park(_parked_with(verdicts), PROFILE)
                assert out["message"] == "unresolved major or must_fix findings", (sev, verdict, marks)
                assert [f["id"] for f in out["findings"]] == [f"{persona}#0"]


def test_waive_keeps_the_deep_review_of_a_raised_campaign(waiver_world, monkeypatch):
    cfg, cid, _, _, _ = waiver_world
    st = S.read_state(cfg, cid)
    st.update(raised=True, lean={"tiers": True})
    S.write_state(cfg, cid, st)
    profile = Q.resolve_profile(cfg, st.get("profile"))
    monkeypatch.setattr(Q, "resolve_profile",
                        lambda *a, **k: {**profile, "reviewers": [CONF, TEST, ADV]})
    real = Q.apply_resume

    def boom(*_a, **_k):
        raise ValueError("resume failed")

    monkeypatch.setattr(Q, "apply_resume", boom)
    with pytest.raises(ValueError, match="resume failed"):
        Q.apply_waive_advisory(cfg, cid)
    st = S.read_state(cfg, cid)
    assert st["state"] == "PARKED" and not st.get("deep_close") and not st.get("review_carry")

    monkeypatch.setattr(Q, "apply_resume", real)
    out = Q.apply_waive_advisory(cfg, cid)
    assert out["classification"]["target"] == "REVIEWING"
    st = S.read_state(cfg, cid)
    assert st["state"] == "REVIEWING" and st["deep_close"]["status"] == "pending"
    assert "verdicts" not in st["last_review"]              # a fresh review of every persona
    assert {e["title"] for e in st["review_carry"]} == {f"n{i}" for i in range(6)}
    assert [e["status"] for e in S.read_ledger(cfg, cid, types=["deep_close"])] == ["pending"]

    # the deep review ran: a second advisory park closes
    st.update(state="PARKED", park={"reason": "loop_exhausted", "detail": _LOOP_DETAIL},
              deep_close={"status": "done"},
              last_review={"score": 76, "verdict": "fix", "waived": [],
                           "verdicts": _score_only_fix_verdicts()})
    assert Q.classify_advisory_park(st, Q.resolve_profile())["target"] == "CLOSING"


def test_waive_by_completes_the_mailbox_addresses(waiver_world):
    from types import SimpleNamespace
    from nightwright import completion as C
    ctx = SimpleNamespace(obj=waiver_world[0], params={}, parent=None, find_root=lambda: ctx)
    assert "conductor" in [i.value for i in C.complete_actor(ctx, None, "con")]


def _waive(cfg, cid, *args):
    return CliRunner().invoke(cli, ["queue", "waive-advisory", cid, *args], env=_ENV(cfg))


def _doc(result):
    """The single JSON document of a `--json` run."""
    payload = json.loads(result.stdout)
    assert payload["schema"] == "nw.queue.waive_advisory.v1"
    return payload


_ONE_MINOR = [{"severity": "minor", "title": "n"}]


@pytest.mark.parametrize("extra", [[], ["--yes"]])
def test_waive_spec_review_refuses_a_spec_nobody_reviewed(tmp_path, monkeypatch, extra):
    cfg, cid, worktree, spec_rel = _spec_review_parked(tmp_path, monkeypatch, _ONE_MINOR)
    path = worktree / spec_rel
    path.write_text(path.read_text() + "\nUnreviewed requirement.\n")
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "-m", "edit after review")
    head, spec_b = _git(worktree, "rev-parse", "HEAD"), path.read_bytes()
    r = _waive(cfg, cid, *extra)
    assert r.exit_code != 0 and "differs from the reviewed spec" in r.output
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert _git(worktree, "rev-parse", "HEAD") == head and path.read_bytes() == spec_b


def test_waive_bad_campaign_id_creates_nothing(waiver_world):
    cfg = waiver_world[0]
    root = S.campaigns_dir(cfg)
    escaped = root.parent / "escaped"
    before = sorted(p.name for p in root.iterdir())
    for cid in ("IDEA-9999-mistyped", "../escaped"):
        r = _waive(cfg, cid, "--yes")
        assert r.exit_code != 0
    assert sorted(p.name for p in root.iterdir()) == before
    assert not escaped.exists()


@pytest.mark.parametrize("by", ["nobody", "human"])
def test_waive_bad_by_refused_alike(waiver_world, by):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    spec_b = (worktree / spec_rel).read_bytes()
    dry, yes = _waive(cfg, cid, "--by", by), _waive(cfg, cid, "--by", by, "--yes")
    for r in (dry, yes):
        assert r.exit_code != 0 and isinstance(r.exception, SystemExit), r.exception
        assert "Error:" in r.output
    assert dry.output == yes.output
    assert _doc(_waive(cfg, cid, "--by", by, "--json"))["written"] is False
    assert (worktree / spec_rel).read_bytes() == spec_b


@pytest.mark.parametrize("park", ["conformance", "spec"])
def test_waive_git_failure_reports_the_cause(request, tmp_path, monkeypatch, park):
    if park == "conformance":
        cfg, cid, worktree, spec_rel = request.getfixturevalue("waiver_world")[:4]
    else:
        cfg, cid, worktree, spec_rel = _spec_review_parked(tmp_path, monkeypatch, _ONE_MINOR)
        _commit_reviewed_draft(cfg, cid, worktree, spec_rel)
    head, spec_b = _git(worktree, "rev-parse", "HEAD"), (worktree / spec_rel).read_bytes()

    def boom(*_a, **_k):
        raise G.GitError(["git", "commit"], 1, "hook said no")

    monkeypatch.setattr(SW, "commit_staged", boom)
    r = _waive(cfg, cid, "--yes")
    assert r.exit_code != 0 and isinstance(r.exception, SystemExit), r.exception
    assert "hook said no" in r.output
    assert "hook said no" in _doc(_waive(cfg, cid, "--yes", "--json"))["classification"]["message"]
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert _git(worktree, "rev-parse", "HEAD") == head
    assert (worktree / spec_rel).read_bytes() == spec_b


def test_waiver_goes_before_the_real_clock_log_not_a_fenced_one():
    text = "# T\n\n```\n## Clock Log\n```\n\nbody\n\n## Clock Log\n\n- e\n"
    head, tail = Q._split_spec_before_clock_log(text)
    assert head.endswith("body\n\n") and tail == "## Clock Log\n\n- e\n"
    assert Q._split_spec_before_clock_log("```\n## Clock Log\n```\n") is None


def _crlf_checkout(worktree, spec_rel):
    _git(worktree, "config", "core.autocrlf", "true")
    (worktree / spec_rel).unlink()
    _git(worktree, "checkout", "--", spec_rel)
    assert b"\r\n" in (worktree / spec_rel).read_bytes()


def test_waive_untouched_crlf_checkout_is_not_dirty(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    _crlf_checkout(worktree, spec_rel)
    r = _waive(cfg, cid, "--yes")
    assert r.exit_code == 0, r.output
    assert _waiver_bullet() in _git(worktree, "show", f"HEAD:{spec_rel}")


@pytest.mark.parametrize("autocrlf", [True, False])
def test_waive_modified_crlf_spec_stays_dirty(waiver_world, autocrlf):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    path = worktree / spec_rel
    if autocrlf:
        _crlf_checkout(worktree, spec_rel)
        path.write_bytes(path.read_bytes() + b"human edit\r\n")
    else:                                   # the conversion itself is a modification here
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    spec_b = path.read_bytes()
    r = _waive(cfg, cid, "--yes")
    assert r.exit_code != 0 and "worktree is dirty" in r.output
    assert path.read_bytes() == spec_b


def test_waive_spec_review_journals_a_dropped_decision_request(tmp_path, monkeypatch):
    cfg, cid, _, _ = _spec_review_parked(tmp_path, monkeypatch, _ONE_MINOR)
    st = S.read_state(cfg, cid)
    st["park"]["decision_request"] = {"kind": "park", "rule": "parked.human",
                                      "rationale": "r", "by": "conductor"}
    S.write_state(cfg, cid, st)
    seen = []
    real = Q.journal
    monkeypatch.setattr(Q, "journal",
                        lambda c, ev, **kw: (seen.append((ev, kw)), real(c, ev, **kw))[1])
    r = _waive(cfg, cid, "--yes")
    assert r.exit_code == 0, r.output
    assert ("decision_request_dropped", {"campaign": cid, "rule": "parked.human"}) in seen


def test_waive_json_dry_run_apply_and_already_applied(waiver_world):
    cfg, cid = waiver_world[:2]
    for args, written in (((), False), (("--yes",), True)):
        r = _waive(cfg, cid, "--json", *args)
        assert r.exit_code == 0, r.output
        payload = _doc(r)
        assert payload["written"] is written and payload["classification"]["kind"] == "waive"
    assert payload["state"] == "CLOSING"
    for args in ((), ("--yes",)):
        r = _waive(cfg, cid, "--json", *args)
        assert r.exit_code == 0 and _doc(r)["kind"] == "already_applied"


@pytest.mark.parametrize("failure", ["not parked", "dirty"])
def test_waive_json_failures_are_one_document(waiver_world, failure):
    cfg, cid, worktree = waiver_world[:3]
    if failure == "dirty":
        (worktree / "extra.txt").write_text("dirty\n")
        runs, message = [["--yes"]], "worktree is dirty"
    else:
        st = S.read_state(cfg, cid)
        st["state"] = "IMPLEMENTING"
        S.write_state(cfg, cid, st)
        runs, message = [[], ["--yes"]], "not an advisory-only review park"
    for args in runs:
        r = _waive(cfg, cid, "--json", *args)
        assert r.exit_code != 0
        payload = _doc(r)
        assert payload["written"] is False and payload["classification"]["message"] == message


# ---- the safety check's gaps -----------------------------------------------------------------

def _parked_world(request, tmp_path, monkeypatch, kind):
    if kind == "conformance":
        return request.getfixturevalue("waiver_world")[:4]
    return _spec_review_parked(tmp_path, monkeypatch, _ONE_MINOR)


def _escalate(cfg, cid):
    return ESC.apply_escalate(cfg, ESC.plan_escalate(
        cfg, campaign=cid, question="which way?", options=["a", "b"], recommend=1,
        facts=[], frm="conductor", topic="scope"))


def _repark(cfg, cid):
    with S.item_lock(cfg, cid):
        st = S.read_state(cfg, cid)
        park = st["park"]
        Q._park(cfg, st, park["reason"], park["detail"], park["resume_to"], by="tick")


@pytest.mark.parametrize("change", [_escalate, _repark])
@pytest.mark.parametrize("kind", ["conformance", "spec"])
def test_waive_refuses_when_the_park_changes_before_the_transition(
        request, tmp_path, monkeypatch, kind, change):
    cfg, cid, worktree, spec_rel = _parked_world(request, tmp_path, monkeypatch, kind)
    before = S.read_state(cfg, cid)
    real = DEC.record

    def record_then_change(cfg_, **kw):
        out = real(cfg_, **kw)
        monkeypatch.setattr(DEC, "record", real)
        change(cfg, cid)
        return out

    monkeypatch.setattr(DEC, "record", record_then_change)
    r = _waive(cfg, cid, "--yes")
    assert r.exit_code != 0 and "the park changed" in r.output
    st = S.read_state(cfg, cid)
    assert st["state"] == "PARKED"
    assert st.get("last_review") == before.get("last_review")
    if change is _escalate:
        assert st["park"]["reason"] == "human_decision" and ESC.open_for(cfg, cid)
    # the decision that was already recorded is marked as not applied
    assert any("was not applied" in (e.get("text") or "")
               for e in S.read_ledger(cfg, cid, types=["note"]))
    assert not Q._waiver_note_in_ledger(cfg, cid)
    # a retry on the original park finishes without a second commit
    head = _git(worktree, "rev-parse", "HEAD")
    if change is _escalate:
        ESC.withdraw(cfg, ESC.open_for(cfg, cid)["id"], "moot", "conductor")
        st = S.read_state(cfg, cid)
        st["park"] = before["park"]
        S.write_state(cfg, cid, st)
    r = _waive(cfg, cid, "--yes")
    assert r.exit_code == 0, r.output
    assert _git(worktree, "rev-parse", "HEAD") == head
    assert (worktree / spec_rel).read_text().count(_waiver_bullet()) == 1


@pytest.mark.parametrize("kind", ["conformance", "spec"])
def test_waive_records_no_decision_when_the_park_changed_before_it(
        request, tmp_path, monkeypatch, kind):
    cfg, cid, _, _ = _parked_world(request, tmp_path, monkeypatch, kind)
    if kind == "conformance":
        resume = Q.apply_resume
        monkeypatch.setattr(Q, "apply_resume",
                            lambda *a, **kw: (_repark(cfg, cid), resume(*a, **kw))[1])
    else:
        commit = Q._waive_spec_review_commit_phase
        monkeypatch.setattr(Q, "_waive_spec_review_commit_phase",
                            lambda *a, **kw: (commit(*a, **kw), _repark(cfg, cid)))
    r = _waive(cfg, cid, "--yes")
    assert r.exit_code != 0 and "the park changed" in r.output
    assert not [d for d in DEC.read(cfg, campaign=cid) if d["kind"] == "resume"]


def test_waive_rollback_keeps_a_newer_review(waiver_world, monkeypatch):
    cfg, cid = waiver_world[:2]

    def newer_review(cfg_, plan, **kw):
        st = S.read_state(cfg, cid)
        st["last_review"] = {"score": 50, "verdict": "fix", "verdicts": {}}
        S.write_state(cfg, cid, st)
        raise ValueError("the park changed")

    monkeypatch.setattr(Q, "apply_resume", newer_review)
    with pytest.raises(ValueError):
        Q.apply_waive_advisory(cfg, cid)
    assert S.read_state(cfg, cid)["last_review"]["score"] == 50


def test_waive_refuses_while_an_escalation_is_pending(waiver_world, monkeypatch):
    cfg, cid, worktree = waiver_world[:3]
    head = _git(worktree, "rev-parse", "HEAD")
    monkeypatch.setattr(ESC, "open_for", lambda *_a: {"id": "ESC-0007"})
    for args in ((), ("--yes",)):
        r = _waive(cfg, cid, *args)
        assert r.exit_code != 0 and "ESC-0007" in r.output
    assert _git(worktree, "rev-parse", "HEAD") == head


def test_classify_ignores_the_phrase_quoted_in_a_failing_gates_park():
    quote = "the conformance review still asks for fixes: x"
    for detail in (f"3/3 implement loops used; still failing gates: {quote}",
                   f"3/3 implement loops used; still failing gates: a\n{_LOOP_DETAIL}",
                   quote):
        st = _parked_with(_score_only_fix_verdicts())
        st["park"]["detail"] = detail
        assert Q.classify_advisory_park(st, PROFILE)["message"] == \
            "not an advisory-only review park"


def test_classify_lists_a_stored_demoted_major_and_refuses_a_demoted_must_fix():
    minors = [_f("minor", f"n{i}") for i in range(6)]
    for sev in ("major", "must_fix"):
        verdicts = {CONF: _rv("pass", dict(_f(sev, "old"), demoted=True)),
                    TEST: _rv("fix", *minors), ADV: _rv("pass")}
        out = Q.classify_advisory_park(_parked_with(verdicts), PROFILE)
        if sev == "major":
            assert out["kind"] == "waive"
            assert out["left_advisory"] == [{"id": f"{CONF}#0", "severity": sev, "title": "old"}]
        else:
            assert out["message"] == "unresolved major or must_fix findings"
            assert [f["id"] for f in out["findings"]] == [f"{CONF}#0"]


def _record_review_head(cfg, cid, sha):
    st = S.read_state(cfg, cid)
    st["lean"] = {"packet": True}
    loop = int((st.get("counters") or {}).get("loops") or 0) + 1
    st["review_heads"] = {str(loop): sha}
    S.write_state(cfg, cid, st)


def test_waive_refuses_a_head_nobody_reviewed(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    _record_review_head(cfg, cid, _git(worktree, "rev-parse", "HEAD"))
    (worktree / "late.txt").write_text("unreviewed\n")
    _git(worktree, "add", "late.txt")
    _git(worktree, "commit", "-q", "-m", "after the review")
    head = _git(worktree, "rev-parse", "HEAD")
    for args in ((), ("--yes",)):
        r = _waive(cfg, cid, *args)
        assert r.exit_code != 0 and "not the reviewed commit" in r.output
    assert _git(worktree, "rev-parse", "HEAD") == head
    assert S.read_state(cfg, cid)["state"] == "PARKED"


@pytest.mark.parametrize("killed", [False, True])
def test_waive_retry_accepts_its_own_commit_on_the_reviewed_head(waiver_world, monkeypatch, killed):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    _record_review_head(cfg, cid, _git(worktree, "rev-parse", "HEAD"))
    real = Q.apply_resume

    def boom(*_a, **_k):
        raise KeyboardInterrupt if killed else ValueError("resume failed")

    monkeypatch.setattr(Q, "apply_resume", boom)
    with pytest.raises(KeyboardInterrupt if killed else ValueError):
        Q.apply_waive_advisory(cfg, cid)
    head = _git(worktree, "rev-parse", "HEAD")
    monkeypatch.setattr(Q, "apply_resume", real)
    r = _waive(cfg, cid, "--yes")
    assert r.exit_code == 0, r.output
    assert _git(worktree, "rev-parse", "HEAD") == head


@pytest.mark.parametrize("kind", ["conformance", "spec"])
def test_waive_json_failure_tells_what_landed(request, tmp_path, monkeypatch, kind):
    cfg, cid, worktree, _ = _parked_world(request, tmp_path, monkeypatch, kind)

    def boom(*_a, **_k):
        raise OSError("disk full")

    before = _git(worktree, "rev-parse", "HEAD")
    monkeypatch.setattr(Q, "_enter_slot_or_wait", boom)
    r = _waive(cfg, cid, "--yes", "--json")
    head = _git(worktree, "rev-parse", "HEAD")
    assert r.exit_code != 0 and head != before
    doc = _doc(r)
    assert doc["written"] is True and doc["waiver_commit"] == head and doc["state"] == "PARKED"
    assert "disk full" in doc["classification"]["message"]
    assert head[:12] in _waive(cfg, cid, "--yes").output
    # nothing landed: still false
    (worktree / "extra.txt").write_text("dirty\n")
    _git(worktree, "add", "extra.txt")
    doc = _doc(_waive(cfg, cid, "--yes", "--json"))
    assert doc["written"] is False and doc["waiver_commit"] is None


@pytest.mark.parametrize("kind", ["conformance", "spec"])
def test_waive_retry_by_another_actor_adds_no_second_waiver(request, tmp_path, monkeypatch, kind):
    cfg, cid, worktree, spec_rel = _parked_world(request, tmp_path, monkeypatch, kind)
    _record_review_head(cfg, cid, _git(worktree, "rev-parse", "HEAD"))
    real = Q._enter_slot_or_wait

    def boom(*_a, **_k):
        raise ValueError("transition failed")

    monkeypatch.setattr(Q, "_enter_slot_or_wait", boom)
    assert _waive(cfg, cid, "--yes").exit_code != 0
    head = _git(worktree, "rev-parse", "HEAD")
    monkeypatch.setattr(Q, "_enter_slot_or_wait", real)
    r = _waive(cfg, cid, "--by", "steward:Meta-Tools", "--yes")
    assert r.exit_code == 0, r.output
    assert _git(worktree, "rev-parse", "HEAD") == head
    text = (worktree / spec_rel).read_text()
    assert text.count("advisory-only review (0 major") == 1 and _waiver_bullet() in text


# ---- second independent review ---------------------------------------------------------------

def _set(cfg, cid, **over):
    st = S.read_state(cfg, cid)
    st.update(over)
    S.write_state(cfg, cid, st)
    return st


def _refused(cfg, cid, text, *, yes=True):
    """Dry run and `--yes` both refuse with `text`; nothing moves."""
    before = S.read_state(cfg, cid)
    for args in ((), ("--yes",)) if yes else ((),):
        r = _waive(cfg, cid, "--json", *args)
        assert r.exit_code != 0, r.output
        message = _doc(r)["classification"]["message"]
        assert text in message, message
    assert S.read_state(cfg, cid) == before


def _commit(worktree, rel, text, msg="commit"):
    (worktree / rel).write_text(text)
    _git(worktree, "add", rel)
    _git(worktree, "commit", "-q", "-m", msg)
    return _git(worktree, "rev-parse", "HEAD")


@pytest.mark.parametrize("by", ["human", "steward:Meta-Tools", "conductor"])
@pytest.mark.parametrize("kind", ["conformance", "spec"])
def test_waive_refuses_a_park_that_holds_a_park_request(request, tmp_path, monkeypatch, kind, by):
    cfg, cid, worktree, _ = _parked_world(request, tmp_path, monkeypatch, kind)
    st = S.read_state(cfg, cid)
    st["park"]["park_request"] = {"reason": "human", "detail": "wait for the demo", "by": by,
                                  "at": S.now_iso()}
    S.write_state(cfg, cid, st)
    head = _git(worktree, "rev-parse", "HEAD")
    _refused(cfg, cid, f"not an advisory-only review park: {by} asked to hold the campaign: "
                       "wait for the demo")
    assert _git(worktree, "rev-parse", "HEAD") == head
    # a later resume ends the hold
    st = Q.apply_resume(cfg, Q.plan_resume(cfg, cid, to="IMPLEMENTING", by="human"))
    assert st["park"] is None and "park_request" not in json.dumps(st)


@pytest.mark.parametrize("record", ["gate", "repo"])
def test_waive_refuses_an_unreviewed_head_without_the_packet(waiver_world, record):
    cfg, cid, worktree, _, _ = waiver_world
    reviewed = _git(worktree, "rev-parse", "HEAD")
    st = S.read_state(cfg, cid)
    if record == "gate":                    # the gate's head wins over a newer `repo.head`
        st["last_gate"] = {"ok": True, "head": reviewed}
    st["repo"]["head"] = reviewed
    S.write_state(cfg, cid, st)
    late = _commit(worktree, "late.txt", "unreviewed\n")
    if record == "gate":
        st["repo"]["head"] = late
        S.write_state(cfg, cid, st)
    _refused(cfg, cid, "is not the reviewed commit")
    assert _git(worktree, "rev-parse", "HEAD") == late


def test_waive_refuses_when_no_reviewed_commit_is_recorded(waiver_world):
    cfg, cid = waiver_world[:2]
    st = S.read_state(cfg, cid)
    st["repo"]["head"] = None
    st.pop("last_gate", None)
    S.write_state(cfg, cid, st)
    _refused(cfg, cid, "no reviewed commit is recorded")


def test_the_gated_head_is_the_commit_the_reviewers_see(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, [impl_done(), review()]))
    cid = added(cfg, monkeypatch)
    for _ in range(6):
        Q.tick(cfg)
        st = S.read_state(cfg, cid)
        if st["state"] == "REVIEWING":
            break
    assert st["state"] == "REVIEWING"
    head = _git(Path(st["repo"]["worktree"]), "rev-parse", "HEAD")
    assert st["last_gate"]["head"] == head == st["repo"]["head"]
    assert head != st["repo"]["base_sha_at_open"]


@pytest.mark.parametrize("edit", ["none", "human commit"])
def test_waive_after_the_deep_review_of_its_own_commit(waiver_world, monkeypatch, edit):
    """The deep review runs on the waiver commit, one commit after the gated head."""
    cfg, cid, worktree, _, _ = waiver_world
    _set(cfg, cid, raised=True, lean={"tiers": True},
         last_gate={"ok": True, "head": _git(worktree, "rev-parse", "HEAD")})
    profile = Q.resolve_profile(cfg)
    monkeypatch.setattr(Q, "resolve_profile",
                        lambda *a, **k: {**profile, "reviewers": [CONF, TEST, ADV]})
    assert Q.apply_waive_advisory(cfg, cid)["classification"]["target"] == "REVIEWING"
    again = {CONF: _rv("pass"), TEST: _rv("fix", *[_f("minor", f"deep{i}") for i in range(6)]),
             ADV: _rv("pass")}
    _set(cfg, cid, state="PARKED", deep_close={"status": "done"},
         park={"reason": "loop_exhausted", "detail": _LOOP_DETAIL, "resume_to": "IMPLEMENTING"},
         last_review={"score": 70, "verdict": "fix", "waived": [], "verdicts": again})
    if edit == "human commit":
        _commit(worktree, "late.txt", "unreviewed\n")
        _refused(cfg, cid, "is not the reviewed commit")
        return
    r = _waive(cfg, cid, "--yes")
    assert r.exit_code == 0, r.output
    assert S.read_state(cfg, cid)["state"] == "CLOSING"


def test_spec_review_waive_keeps_a_humans_note(tmp_path, monkeypatch):
    cfg, cid, _, _ = _spec_review_parked(tmp_path, monkeypatch, _ONE_MINOR)
    _set(cfg, cid, pending_brief={"source": "spec_reviewer", "must_fix": [],
                                  "human_notes": ["keep it to the CLI"]})
    _refused(cfg, cid, "not an advisory-only review park: a human note is waiting for the "
                       "spec writer")
    assert S.read_state(cfg, cid)["pending_brief"]["human_notes"] == ["keep it to the CLI"]


@pytest.mark.parametrize("findings", [[], None, ["not a finding"]])
def test_classify_refuses_a_revise_without_findings(findings):
    st = {"park": {"reason": "spec_review_exhausted", "detail": Q._UNCHANGED_SPEC_REVIEW_DETAIL}}
    out = Q.classify_advisory_park(st, PROFILE, {"verdict": "revise", "findings": findings})
    assert out["kind"] == "refuse"
    assert out["message"] == ("not an advisory-only review park: the review asks for a revision "
                              "but lists no findings")


# mutations that survived the first tests

@pytest.mark.parametrize("extra", ["second file", "other spec text"])
def test_own_commit_exception_covers_the_waiver_only(waiver_world, extra):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    reviewed = _git(worktree, "rev-parse", "HEAD")
    st = _set(cfg, cid, last_gate={"ok": True, "head": reviewed})
    clf = Q.classify_advisory_park(st, Q.resolve_profile(cfg))
    path = worktree / spec_rel
    path.write_text(Q._spec_text_with_waiver(path.read_text(), "conductor", clf["waived"],
                                             clf["left_advisory"]))
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "-m", "waiver")
    assert Q.plan_waive_advisory(cfg, cid)["classification"]["kind"] == "waive"
    if extra == "second file":
        (worktree / "late.txt").write_text("unreviewed\n")
        _git(worktree, "add", "late.txt")
    else:
        path.write_text(path.read_text().replace(_DECISION_MARK, _DECISION_MARK + " And more."))
        assert "And more." in path.read_text()
        _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "--amend", "-m", "waiver and more")
    _refused(cfg, cid, "is not the reviewed commit")


def test_own_accept_commit_exception_needs_the_exact_text(tmp_path, monkeypatch):
    cfg, cid, worktree, spec_rel = _spec_review_parked(tmp_path, monkeypatch, _ONE_MINOR)
    _commit_reviewed_draft(cfg, cid, worktree, spec_rel)
    path = worktree / spec_rel
    waived = [{"id": "spec_reviewer#0", "severity": "minor", "title": "n"}]
    text = Q._spec_text_with_waiver(path.read_text(), "conductor", waived, [])
    text = text.replace("status: draft", "status: accepted", 1)
    _commit(worktree, spec_rel, text, "accept")
    assert Q.plan_waive_advisory(cfg, cid)["classification"]["kind"] == "waive"
    path.write_text(text.replace(_DECISION_MARK, _DECISION_MARK + " And more."))
    assert "And more." in path.read_text()
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "--amend", "-m", "accept and more")
    _refused(cfg, cid, "the spec at HEAD differs from the reviewed spec")


@pytest.mark.parametrize("reviewers, target", [([CONF, TEST, ADV], "REVIEWING"),
                                               ([CONF, TEST], "CLOSING")])
def test_a_pending_deep_review_runs_only_while_its_reviewer_exists(reviewers, target):
    verdicts = {k: v for k, v in _score_only_fix_verdicts().items() if k in reviewers}
    st = _parked_with(verdicts, deep_close={"status": "pending", "loop": 3}, raised=True,
                      lean={"tiers": True})
    out = Q.classify_advisory_park(st, {**PROFILE, "reviewers": reviewers})
    assert (out["kind"], out["target"]) == ("waive", target)


# dirty tree

@pytest.mark.parametrize("kind", ["conformance", "spec"])
def test_waive_dry_run_reports_a_dirty_tree_as_yes_does(request, tmp_path, monkeypatch, kind):
    cfg, cid, worktree, _ = _parked_world(request, tmp_path, monkeypatch, kind)
    (worktree / "README.md").write_text("tracked edit\n")
    _git(worktree, "add", "README.md")
    _refused(cfg, cid, "worktree is dirty")


def test_spec_review_waive_tolerates_untracked_files_as_the_accept_does(tmp_path, monkeypatch):
    cfg, cid, worktree, spec_rel = _spec_review_parked(tmp_path, monkeypatch, _ONE_MINOR)
    (worktree / "scratch.txt").write_text("mine\n")
    for args in ((), ("--yes",)):
        r = _waive(cfg, cid, *args)
        assert r.exit_code == 0, r.output
    assert S.read_state(cfg, cid)["state"] == "IMPLEMENTING"
    assert (worktree / "scratch.txt").read_text() == "mine\n"
    assert _git(worktree, "show", "--name-only", "--format=", "HEAD") == spec_rel


def test_conformance_waive_refuses_untracked_files(waiver_world):
    """The close commits every untracked file, so this one would merge unreviewed."""
    cfg, cid, worktree = waiver_world[:3]
    (worktree / "scratch.txt").write_text("nobody reviewed this\n")
    _refused(cfg, cid, "worktree is dirty")


# spec bytes

def test_waiver_keeps_every_existing_byte_of_a_mixed_eol_spec(waiver_world):
    cfg, cid, worktree, spec_rel, _ = waiver_world
    _enrich_spec_for_waiver(worktree, spec_rel)
    path = worktree / spec_rel
    old = path.read_bytes().replace(b"\n## Clock Log\n", b"trailing  \r\n\n\n## Clock Log\n")
    assert old.count(b"\r\n") == 1
    path.write_bytes(old)
    _git(worktree, "add", spec_rel)
    _git(worktree, "commit", "-q", "-m", "one CRLF line")
    _reviewed(cfg, cid)
    r = _waive(cfg, cid, "--yes")
    assert r.exit_code == 0, r.output
    new = path.read_bytes()
    at = old.index(b"## Clock Log")
    assert new.startswith(old[:at]) and new.endswith(old[at:])
    assert _waiver_bullet().encode() in new[at:] and new.count(b"\r\n") == 1


@pytest.mark.parametrize("fence", ["````\n```\ncode\n````", "~~~\n```\n~~~",
                                   "```text\n```python\n```", "```\n~~~\n```",
                                   "``` inline ``` text", "```\nnever closed"])
def test_waiver_is_found_after_any_fence(fence):
    waived = [{"id": "t#0", "severity": "minor", "title": "n"}]
    text = f"# T\n\n{fence}\n\nbody\n"
    once = Q._spec_text_with_waiver(text, "conductor", waived, [])
    assert Q._spec_waiver_author(once, waived) == "conductor"
    assert Q._spec_text_with_waiver(once, "conductor", waived, []) == once
    logged = f"# T\n\n{fence}\n\n## Clock Log\n\n- e\n"
    assert Q._split_spec_before_clock_log(logged)[1] == "## Clock Log\n\n- e\n"


def test_a_waiver_quoted_in_a_nested_fence_does_not_count():
    waived = [{"id": "t#0", "severity": "minor", "title": "n"}]
    block = Q._waiver_subsection_text("conductor", waived, [])
    assert Q._spec_waiver_author(f"````\n```\n{block}```\n{block}````\n", waived) is None


def test_plain_resume_json_has_no_waiver_field(waiver_world):
    cfg, cid = waiver_world[:2]
    r = CliRunner().invoke(cli, ["queue", "resume", cid, "--yes", "--json"], env=_ENV(cfg))
    assert r.exit_code == 0, r.output
    assert "decision_written" not in r.stdout


def test_a_park_with_a_triager_sort_waives_only_what_blocks():                      # SPEC-0688 AC9
    minors = [_f("minor", f"n{i}") for i in range(4)]
    sort = [{"id": f"{TEST}#{i}", "title": f"n{i}", "files": ["a.py"], "severity": "minor",
             "decision": d, "reason": "r"} for i, d in enumerate(("fix_now", "later", "waive"))]
    st = {"park": {"reason": "loop_exhausted",
                   "detail": "3/3 implement loops used; the conformance review still asks for "
                             "fixes: n0"},
          "last_review": {"verdicts": {CONF: _rv("pass"), TEST: _rv("pass", *minors),
                                       ADV: _rv("pass")}, "waived": [], "sort": sort}}
    before = json.dumps(st, sort_keys=True)
    out = Q.classify_advisory_park(st, PROFILE)
    assert out["kind"] == "waive" and out["target"] == "CLOSING"
    waived = {f["title"] for f in out["waived"]}
    assert "n0" in waived and not waived & {"n1", "n2"}      # `later` stays later
    assert json.dumps(st, sort_keys=True) == before


@pytest.mark.parametrize("severity", ["major", "must_fix"])
def test_waiving_does_not_count_an_advisory_reviewers_major(waiver_world, severity):
    cfg, cid, worktree, spec_rel, _cap = waiver_world
    st = S.read_state(cfg, cid)
    declare(Path(st["repo"]["root"]), name="board_check", extra="required: false\n",
            reviewers=(CONF, TEST, ADV, "board_check"), commit=False)
    st["last_review"]["verdicts"]["board_check"] = _rv(
        "pass", _f(severity, "advice"), _f("minor", "small advice"))
    S.write_state(cfg, cid, st)
    _reviewed(cfg, cid)
    res = CliRunner().invoke(cli, ["queue", "waive-advisory", cid, "--yes"], env=_ENV(cfg))
    assert res.exit_code == 0, res.output
    outcome = S.read_ledger(cfg, cid, types=["review_outcome"])[-1]
    assert (outcome["major"], outcome["must_fix"]) == (0, 0)
    lr = S.read_state(cfg, cid)["last_review"]
    assert sorted(f["title"] for f in lr["advisory"]) == ["advice", "small advice"]
    assert lr["must_fix"] == 0
    assert not {"advice", "small advice"} & {w["title"] for w in lr["waived"]}


@pytest.mark.parametrize("reporters,category", [(("board_check",), "security"),
                                                (("board_check", TEST), None)])
def test_classify_still_refuses_a_must_fix_that_is_not_advisory_only(reporters, category):
    """A security block, or a required co-reporter of a delta-demoted finding (SPEC-0596)."""
    found = dict(_f("must_fix", "real"), category=category)
    verdicts = dict(_score_only_fix_verdicts(), board_check=_rv("pass", found))
    if TEST in reporters:
        verdicts[TEST]["findings"].append(dict(found, demoted=True))
    profile = {**PROFILE, "reviewers": [CONF, TEST, ADV, "board_check"],
               "declared_reviewers": {"board_check": {"required": False, "settings": {}}}}
    out = Q.classify_advisory_park(_parked_with(verdicts), profile)
    assert out["kind"] == "refuse"
    assert "real" in [f["title"] for f in out["findings"]]
