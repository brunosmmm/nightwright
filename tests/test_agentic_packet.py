"""SPEC-0554: the review packet (`agentic/packet.py`) — AC parsing, the packet built from a
fixture repo across two loops (diff, delta, gates, prior findings and their statuses), the
marshal map (cleaned, failure -> `ac_map: null`), the builder failure, schema validation and the
loop-2 basis enforcement."""
import json
import os
import subprocess

import pytest

from nightwright.agentic import packet as PK
from nightwright.agentic import store as S

pytestmark = pytest.mark.fast

SPEC = """---
id: SPEC-0001
status: accepted
---

## Acceptance criteria

- [ ] `feature.txt` exists, and
      says hello.
- [x] The CLI prints `ok`.

* [ ] third one

## Test plan

- [ ] not an AC
"""


def _git(repo, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True,
                          env=env).stdout.strip()


def _commit(repo, rel, text, msg):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def world(tmp_path):
    repo = tmp_path / "wt"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "docs/specs/0001-x.md", SPEC, "init")
    _git(repo, "checkout", "-q", "-b", "nw/x")
    _commit(repo, "feature.txt", "hello\n", "impl")
    _commit(repo, "tests/test_feature.py", "def test_exists():\n    assert True\n", "test")
    cfg = {"data_dir": str(tmp_path / "data")}
    st = {"id": "SPEC-0001-20261111-ab12", "spec_id": "SPEC-0001", "project": "P",
          "lean": {"packet": True}, "counters": {"loops": 0},
          "repo": {"worktree": str(repo), "base": "main"},
          "spec": {"rel_path": "docs/specs/0001-x.md"},
          "last_gate": {"results": [
              {"name": "pytest", "ok": True, "required": True, "exit_code": 0,
               "log": "gates/001-pytest.log", "flaky": ["tests/t.py::test_f"],
               "summary": {"passed": 3, "failed": 0, "failing": []}}]}}
    S.campaign_dir(cfg, st["id"]).mkdir(parents=True)
    return cfg, st, repo


def test_parse_acs_verbatim_in_order():
    assert PK.parse_acs(SPEC) == [
        {"id": "AC1", "text": "`feature.txt` exists, and says hello."},
        {"id": "AC2", "text": "The CLI prints `ok`."},
        {"id": "AC3", "text": "third one"}]
    assert PK.parse_acs("## Context\n\n- [ ] no\n") == []


def test_build_two_loops(world):
    cfg, st, repo = world
    meta = PK.build(cfg, st)
    assert meta == {"loop": 1, "ok": True, "mode": "full", "path": "packet-loop-1.json",
                    "marshal": "pending", "bytes": meta["bytes"],
                    "head": _git(repo, "rev-parse", "HEAD")}
    cdir = S.campaign_dir(cfg, st["id"])
    p1 = json.loads((cdir / "packet-loop-1.json").read_text())
    assert PK.validate(p1) == []
    assert p1["head"] == _git(repo, "rev-parse", "HEAD") and p1["prev_head"] is None
    assert [s["path"] for s in p1["diff"]["stat"]] == ["feature.txt", "tests/test_feature.py"]
    assert "+hello" in (cdir / "packet-loop-1.diff").read_text()
    assert p1["delta"] is None and p1["ac_map"] is None and p1["findings"] == []
    assert p1["candidates"] == {"hunks": ["feature.txt:1", "tests/test_feature.py:1-2"],
                                "tests": ["tests/test_feature.py::test_exists"]}
    assert p1["gates"]["flaky"] == ["tests/t.py::test_f"]
    assert p1["gates"]["results"][0]["summary"] == {"passed": 3, "failed": 0}
    assert p1["pointers"]["gate_logs"] == ["gates/001-pytest.log"]
    assert st["review_heads"] == {"1": p1["head"]}
    # loop 1's verdicts, as `_begin_review` keeps them when loop 2's review starts
    st["packet"] = meta
    st["last_review"] = {"verdicts": {
        "conformance_reviewer": {"loop": 0, "findings": [
            {"severity": "must_fix", "title": "wrong text", "files": ["feature.txt"]},
            {"severity": "minor", "title": "style", "files": []}]},
        "adversarial_reviewer": {"loop": 0, "findings": [
            {"severity": "major", "title": "waived one", "files": ["x.py"]}]}},
        "waived": [{"title": "style", "files": [], "reason": "taste"}]}
    st["counters"]["loops"] = 1                 # the fix route counts the loop, then REVIEWING
    PK.remember_verdicts(st)
    st["human_overrides"] = {"waive": [{"title": "waived one", "files": ["x.py"],
                                        "reason": "not in scope"}]}
    _commit(repo, "feature.txt", "better\n", "fix")
    meta2 = PK.build(cfg, st)
    p2 = json.loads((cdir / "packet-loop-2.json").read_text())
    assert PK.validate(p2) == [] and meta2["mode"] == "delta"
    assert p2["prev_head"] == p1["head"] and [s["path"] for s in p2["delta"]["stat"]] == [
        "feature.txt"]
    assert "+better" in (cdir / p2["delta"]["path"]).read_text()
    status = {f["title"]: (f["persona"], f["status"], f["loop"]) for f in p2["findings"]}
    assert status == {"wrong text": ("conformance_reviewer", "open", 1),
                      "style": ("conformance_reviewer", "waived", 1),
                      "waived one": ("adversarial_reviewer", "waived", 1)}
    assert all(len(f["id"]) == 40 for f in p2["findings"])
    assert st["review_heads"]["2"] == p2["head"]


def test_prior_findings_statuses():
    prev = [{"id": "a", "persona": "c", "loop": 1, "severity": "major", "title": "A",
             "status": "open", "evidence": ""},
            {"id": "b", "persona": "c", "loop": 1, "severity": "minor", "title": "B",
             "status": "open", "evidence": ""},
            {"id": "z", "persona": "t", "loop": 1, "severity": "major", "title": "Z",
             "status": "open", "evidence": ""}]
    verdicts = {"c": {"prior_status": [{"id": "a", "status": "fixed", "evidence": "a.py:3"},
                                       {"id": "z", "status": "fixed", "evidence": "not mine"}],
                      "findings": [{"severity": "major", "title": "B", "prior": "b"},
                                   {"severity": "minor", "title": "new", "files": ["n.py"],
                                    "basis": "initial", "demoted": True}]}}
    out = PK.prior_findings("SPEC-1", prev, verdicts, 2)
    by = {f["title"]: f for f in out}
    assert (by["A"]["status"], by["A"]["evidence"]) == ("fixed", "a.py:3")
    assert by["B"]["status"] == "open"                      # omitted: stays open
    assert by["Z"]["status"] == "open"                      # another reviewer's: untouched
    assert by["new"]["advisory"] is True and by["new"]["loop"] == 2
    # raised again after being fixed: open again
    again = PK.prior_findings("SPEC-1", out, {"c": {"findings": [
        {"severity": "major", "title": "A", "files": []}]}}, 3)
    from nightwright.agentic.followups import finding_key
    assert finding_key("SPEC-1", "A", []) != "a"            # different key: a new finding
    assert any(f["title"] == "A" and f["status"] == "open" and f["loop"] == 3 for f in again)


def test_marshal_map_cleaned_and_failure(world):
    cfg, st, _repo = world
    st["packet"] = PK.build(cfg, st)
    ev = PK.apply_marshal(cfg, st, {"ac_map": [
        {"ac": "AC1", "hunks": ["feature.txt:1", "made/up.py:9"], "tests": [],
         "coverage": "partial"},
        {"ac": "AC9", "hunks": [], "tests": [], "coverage": "covered"},
        {"ac": "AC2", "hunks": [], "tests": [], "coverage": "covered"}]})
    doc = PK.load(cfg, st)
    assert doc["ac_map"] == [
        {"ac": "AC1", "hunks": ["feature.txt:1"], "tests": [], "coverage": "partial"},
        {"ac": "AC2", "hunks": [], "tests": [], "coverage": "none"},
        {"ac": "AC3", "hunks": [], "tests": [], "coverage": "none"}]
    assert "ac_map_error" not in doc and PK.validate(doc) == []
    assert ev["ac_map"] is True and ev["none"] == 2 and st["packet"]["marshal"] == "done"
    ev = PK.apply_marshal(cfg, st, None, error="marshal timed out")
    doc = PK.load(cfg, st)
    assert doc["ac_map"] is None and doc["ac_map_error"] == "marshal timed out"
    assert ev["ac_map"] is False and st["packet"]["marshal"] == "failed"
    assert PK.validate(doc) == []


def _spaced(n):
    """`n` separate one-line hunks when added to a file of blank-separated lines."""
    return "".join(f"new {i}\nkeep {i}\n" for i in range(n))


def test_large_file_is_listed_once_and_hides_nothing(world):
    """SPEC-0981: a generated file with hundreds of hunks sorts first and takes one line."""
    cfg, st, repo = world
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "a/board.gen", "".join(f"keep {i}\n" for i in range(450)), "board")
    _git(repo, "checkout", "-q", "nw/x")
    _git(repo, "merge", "-q", "main", "-m", "m")
    _commit(repo, "a/board.gen", _spaced(450), "regenerate")
    _commit(repo, "tests/test_many.py",
            "".join(f"def test_{i}():\n    pass\n\n\n" for i in range(230)), "many tests")
    st["packet"] = PK.build(cfg, st)
    doc = PK.load(cfg, st)
    assert doc["candidates"] == {
        "hunks": ["a/board.gen (450 hunks)", "feature.txt:1", "tests/test_feature.py:1-2",
                  "tests/test_many.py:1-920"],
        "tests": ["tests/test_feature.py::test_exists", "tests/test_many.py (230 tests)"]}
    payload = json.loads(PK.marshal_values(cfg, st)["marshal_input"])
    assert set(payload) == {"acs", "hunks", "tests"}
    assert payload["hunks"] == doc["candidates"]["hunks"]
    PK.apply_marshal(cfg, st, {"ac_map": [
        {"ac": "AC1", "hunks": ["a/board.gen (450 hunks)"], "coverage": "covered",
         "tests": ["tests/test_many.py (230 tests)"]}]})
    doc = PK.load(cfg, st)
    assert PK.validate(doc) == []
    assert doc["ac_map"][0] == {"ac": "AC1", "hunks": ["a/board.gen (450 hunks)"],
                                "tests": ["tests/test_many.py (230 tests)"],
                                "coverage": "covered"}


def _files(**counts):
    return {p: ([f"{p}:{i}" for i in range(n)], n) for p, n in counts.items()}


def test_listed_collapses_the_largest_files_before_it_cuts():
    # under the cap: only a file over the per-file limit is collapsed
    assert PK._listed(_files(a=3, b=2), "hunks", 2, 10) == (["a (3 hunks)", "b:0", "b:1"], 0)
    # over the cap: the largest first, and no further than needed
    assert PK._listed(_files(a=2, b=4, c=3), "hunks", 9, 6) == (
        ["a:0", "a:1", "b (4 hunks)", "c:0", "c:1", "c:2"], 0)
    # more files than the cap: only then is something left out, and counted
    names, cut = PK._listed(_files(a=2, b=1, c=1), "hunks", 9, 2)
    assert (names, cut) == (["a (2 hunks)", "b:0"], 1)


def test_a_cut_list_is_said_in_the_marshals_input(world, monkeypatch):
    cfg, st, _repo = world
    monkeypatch.setattr(PK, "_HUNKS_MAX", 1)
    st["packet"] = PK.build(cfg, st)
    payload = json.loads(PK.marshal_values(cfg, st)["marshal_input"])
    assert payload["hunks"] == ["feature.txt:1"] and payload["hunks_cut"] == 1
    assert "tests_cut" not in payload


def test_clean_map_accepts_every_whole_file_form():
    cand = {"hunks": ["big.gen (384 hunks)", "s.py:1", "s.py:5-9"],
            "tests": ["tests/a.py (57 tests)", "tests/b.py::T::test_x"]}

    def kept(hunks=(), tests=()):
        e = PK.clean_map({"ac_map": [{"ac": "AC1", "hunks": list(hunks), "tests": list(tests),
                                      "coverage": "partial"}]}, [{"id": "AC1"}], cand)[0]
        return e["hunks"], e["tests"]
    whole = ["big.gen (384 hunks)"]
    for form in ("big.gen (384 hunks)", "big.gen", "big.gen (3 hunks)", "big.gen:7-8"):
        assert kept([form]) == (whole, [])
    assert kept(["big.gen", "s.py:5-9", "big.gen:1", "big.gen:2"]) == (whole + ["s.py:5-9"], [])
    assert kept(["s.py"]) == (["s.py"], []) and kept(["s.py (2 hunks)"]) == (["s.py"], [])
    assert kept(["s.py:2", "other.py", "other.py:1", "other.py (4 hunks)"]) == ([], [])
    assert kept(tests=["tests/a.py", "tests/a.py::test_q"]) == ([], ["tests/a.py (57 tests)"])
    assert kept(tests=["tests/b.py::T::test_x", "tests/b.py"]) == (
        [], ["tests/b.py::T::test_x", "tests/b.py"])
    assert kept(tests=["tests/b.py::test_no", "tests/c.py"]) == ([], [])


def test_builder_failure_raises(world):
    cfg, st, _repo = world
    st["repo"] = {"worktree": "/nonexistent", "base": "main"}
    with pytest.raises(ValueError):
        PK.build(cfg, st)
    meta = PK.failed(st, "ValueError: x")
    assert meta["ok"] is False and not list(S.campaign_dir(cfg, st["id"]).glob("packet-*"))


def test_validate_reports_problems():
    assert any(p.startswith("packet.schema:") for p in PK.validate({"schema": "nope"}))
    bad = {"schema": PK.SCHEMA_ID, "campaign": "c", "spec_id": "s", "loop": 1, "head": "h",
           "base": "b", "prev_head": None, "acs": [], "diff": {"stat": [], "path": "d"},
           "delta": {"stat": []}, "ac_map": None,
           "gates": {"results": [], "failing": [], "flaky": []},
           "findings": [{"id": "x", "persona": "p", "loop": 1, "severity": "major",
                         "title": "t", "status": "maybe", "evidence": ""}],
           "pointers": {"spec": None, "diff": "d", "runs": "runs/", "gate_logs": []}}
    probs = PK.validate(bad)
    assert any("status" in p for p in probs) and any("delta.path" in p for p in probs)


def test_enforce_basis_rule():
    doc = {"findings": [
        {"id": "p1", "persona": "c", "loop": 1, "severity": "major", "title": "P1",
         "status": "open", "evidence": "", "files": ["a.py"]},
        {"id": "p2", "persona": "c", "loop": 1, "severity": "minor", "title": "P2",
         "status": "open", "evidence": "", "files": []},
        {"id": "p3", "persona": "c", "loop": 1, "severity": "major", "title": "P3",
         "status": "waived", "evidence": ""},
        {"id": "p4", "persona": "c", "loop": 1, "severity": "major", "title": "P4",
         "status": "open", "evidence": "", "advisory": True}]}
    enf = {"loop": 2, "delta_files": {"a.py"}, "ac_ids": {"AC1", "AC2"}, "doc": doc}
    verdict = {"prior_status": [{"id": "p1", "status": "fixed"}], "findings": [
        {"severity": "must_fix", "title": "reg", "files": ["a.py"], "basis": "delta_regression"},
        {"severity": "must_fix", "title": "reg elsewhere", "files": ["b.py"],
         "basis": "delta_regression"},
        {"severity": "major", "title": "missed", "ac": "AC2", "basis": "missed_ac"},
        {"severity": "major", "title": "missed unknown", "ac": "AC7", "basis": "missed_ac"},
        {"severity": "major", "title": "no basis"},
        {"severity": "minor", "title": "minor elsewhere", "files": ["b.py"],
         "basis": "delta_regression"},
        {"severity": "nit", "title": "nit no basis"},
        {"severity": "info", "title": "info unknown ac", "ac": "AC9", "basis": "missed_ac"},
        {"title": "no severity"}]}
    out, demoted = PK.enforce("SPEC-1", "c", verdict, enf)
    # SPEC-0596: a major / must_fix with an invalid basis stays blocking, marked; only the
    # lower severities are demoted (and counted)
    assert [(f["title"], f.get("prior"), bool(f.get("demoted")),
             bool(f.get("basis_outside_delta"))) for f in out] == [
        ("P2", "p2", False, False), ("reg", None, False, False),
        ("reg elsewhere", None, False, True), ("missed", None, False, False),
        ("missed unknown", None, False, True), ("no basis", None, False, True),
        ("minor elsewhere", None, True, False), ("nit no basis", None, True, False),
        ("info unknown ac", None, True, False), ("no severity", None, True, False)]
    assert demoted == 4
    assert not any(f.get("demoted") and f.get("basis_outside_delta") for f in out)


def test_extend_schema_and_flag_helpers():
    from nightwright.agentic import personas as PS
    s = PK.extend_schema(PS.TEST_REVIEWER_SCHEMA)
    assert "basis" in s["properties"]["findings"]["items"]["properties"]
    assert "prior_status" not in s["required"]
    assert "basis" not in PS.TEST_REVIEWER_SCHEMA["properties"]["findings"]["items"]["properties"]
    off = {"counters": {"loops": 2}}
    assert not PK.on(off) and not PK.marshal_due(off) and PK.run_marks(off, "x", "review") == {}
    on = {"lean": {"packet": True}, "counters": {"loops": 2}}
    assert PK.loop_of(on) == 3 and PK.marshal_due(on)
    on["packet"] = {"loop": 3, "ok": True, "marshal": "done"}
    assert not PK.marshal_due(on)
    assert PK.run_marks(on, "test_reviewer", "review") == {"loop": 3, "packet": True}
    assert PK.run_marks(on, "implementer", "implement") == {"loop": 3, "packet": False}
    PK.remember_verdicts(off)
    assert "packet_prev" not in off


def test_reentry_at_the_same_loop_rebuilds_the_packet(world):
    """REVIEWING re-entered at the same loop (gate retry, resume after a manual commit,
    re-review): `_begin_review` drops the packet meta, the next build has the new head and
    gates, `review_heads` of the loop is refreshed, `packet_prev` stays."""
    from nightwright.agentic import queue as Q
    cfg, st, repo = world
    st["counters"]["loops"] = 1
    first = _git(repo, "rev-parse", "HEAD~1")
    st["review_heads"] = {"1": first}
    st["packet_prev"] = {"loop": 0, "verdicts": {}, "waived": []}
    st["packet"] = PK.build(cfg, st)
    st["packet"]["marshal"] = "done"
    old_head = st["packet"]["head"]
    assert PK.current(st) is not None and not PK.marshal_due(st)
    st["last_review"] = {"verdicts": {"conformance_reviewer": {"loop": 1, "findings": []}}}
    new_head = _commit(repo, "feature.txt", "manual\n", "manual fix")
    assert PK.current(st) is None and PK.marshal_due(st)       # guard: HEAD moved
    st["last_gate"] = {"results": [{"name": "lint", "ok": True, "required": True,
                                    "exit_code": 0, "log": "gates/002-lint.log"}]}
    Q._begin_review(st)
    assert "packet" not in st and st["packet_prev"] == {"loop": 0, "verdicts": {},
                                                        "waived": []}
    st["packet"] = PK.build(cfg, st)
    doc = PK.load(cfg, st)
    assert doc["head"] == new_head != old_head and st["packet"]["head"] == new_head
    assert [r["name"] for r in doc["gates"]["results"]] == ["lint"]
    assert st["review_heads"] == {"1": first, "2": new_head}
    assert doc["prev_head"] == first and PK.current(st) is not None


def test_flag_off_begin_review_is_unchanged(world):
    from nightwright.agentic import queue as Q
    _cfg, st, _repo = world
    st.pop("lean")
    st["packet"] = {"loop": 1, "ok": True}
    st["last_review"] = {"verdicts": {"conformance_reviewer": {"loop": 0}}, "waived": []}
    Q._begin_review(st)
    assert st["packet"] == {"loop": 1, "ok": True} and "packet_prev" not in st
    assert set(st["last_review"]) == {"entry_run"}


# ---- SPEC-0626: the inlined view --------------------------------------------------------------

def _view_doc(**over):
    doc = {"schema": PK.SCHEMA_ID, "campaign": "IDEA-1", "spec_id": "SPEC-0001", "loop": 2,
           "mode": "delta", "head": "h", "base": "b", "prev_head": "p",
           "acs": [{"id": "AC1", "text": 'says "hello" at C:\\x — {{packet_path}}'}],
           "ac_map": [{"ac": "AC1", "hunks": ["a.py:1"], "tests": [], "coverage": "partial"}],
           "candidates": {"hunks": ["a.py:1"], "tests": []},
           "gates": {"results": [{"name": "lint", "ok": True, "log": "gates/001-lint.log"}],
                     "failing": [], "flaky": ["t"]},
           "diff": {"stat": [{"path": "a.py"}], "path": "packet-loop-2.diff"},
           "delta": {"stat": [{"path": "b.py"}], "path": "packet-loop-2.delta.diff"},
           "findings": [{"id": "k1", "title": "a finding"}],
           "pointers": {"spec": "s.md", "diff": "d", "runs": "runs/", "gate_logs": ["g.log"]}}
    doc.update(over)
    return doc


def test_view_keys_order_and_dropped_parts():
    doc = _view_doc()
    before = json.dumps(doc)
    out = PK.view(doc)
    got = json.loads(out)
    assert list(got) == ["loop", "mode", "head", "base", "prev_head", "acs", "ac_map", "gates",
                         "diff_stat", "delta_stat", "findings"]
    assert got["acs"] == doc["acs"] and got["ac_map"] == doc["ac_map"]
    assert got["gates"] == {"results": [{"name": "lint", "ok": True}], "failing": [],
                            "flaky": ["t"]}
    assert got["diff_stat"] == doc["diff"]["stat"] and got["delta_stat"] == doc["delta"]["stat"]
    assert got["findings"] == doc["findings"]
    assert ".log" not in out and ".diff" not in out and "runs/" not in out
    assert "—" in out                                        # ensure_ascii=False
    assert json.dumps(doc) == before                         # not modified
    failed = json.loads(PK.view(_view_doc(ac_map=None, ac_map_error="boom", delta=None)))
    assert list(failed)[6:8] == ["ac_map", "ac_map_error"]
    assert failed["ac_map_error"] == "boom" and failed["delta_stat"] is None


def test_view_over_the_cap_is_cut_at_a_line():
    doc = _view_doc(findings=[{"id": f"k{i}", "evidence": "e" * 390} for i in range(200)])
    small = json.loads(PK.view(_view_doc(findings=[])))
    whole = json.dumps({**small, "findings": doc["findings"]}, indent=2,
                       ensure_ascii=False).splitlines()
    body, marker = PK.view(doc).rsplit("\n", 1)
    kept = body.splitlines()
    assert len(body) <= PK._VIEW_MAX_CHARS
    assert kept == whole[:len(kept)]                          # cut at a line boundary
    assert marker == f"… packet truncated: {len(whole) - len(kept)} more line(s)"
    assert '"AC1"' in body                                    # ACs are cut last


def test_note_inlines_the_view_and_keeps_braces_literal():
    for mode in ("full", "delta"):
        doc = _view_doc(mode=mode)
        out = PK.note({"review_mode": mode, "packet_view": PK.view(doc), "packet_loop": 2,
                       "base": "p", "prior_findings": "(none)", "packet_path": "/data/x.json"})
        block = out.split("```json\n", 1)[1].split("\n```", 1)[0]
        assert json.loads(block)["acs"] == doc["acs"]        # `{{packet_path}}` stays literal
        assert "/data/x.json" not in out and "there is no packet\nfile to open" in out
        assert "diff.path" not in out and "gate logs" not in out
        assert "any file in the worktree" in out


def test_a_later_finding_is_waived_in_the_next_loops_packet(world):                 # SPEC-0688 AC12
    cfg, st, repo = world
    st["packet"] = PK.build(cfg, st)
    found = [{"severity": "minor", "title": t, "files": ["feature.txt"]}
             for t in ("fix me", "do it later", "nobody sorted")]
    sort = [{"id": f"conformance_reviewer#{i}", "title": f["title"], "files": f["files"],
             "severity": "minor", "decision": d, "reason": "r"}
            for i, (f, d) in enumerate(zip(found, ("fix_now", "later")))]
    st["last_review"] = {"verdicts": {"conformance_reviewer": {"loop": 0, "findings": found}},
                         "waived": [], "sort": sort}
    st["counters"]["loops"] = 1
    PK.remember_verdicts(st)
    assert [d["title"] for d in st["packet_prev"]["later"]] == ["do it later"]
    _commit(repo, "feature.txt", "better\n", "fix")
    PK.build(cfg, st)
    doc = json.loads((S.campaign_dir(cfg, st["id"]) / "packet-loop-2.json").read_text())
    assert PK.validate(doc) == []
    assert {f["title"]: (f["status"], f["evidence"]) for f in doc["findings"]} == {
        "fix me": ("open", ""), "nobody sorted": ("open", ""),
        "do it later": ("waived", "triager: later, filed at close")}
