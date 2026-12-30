"""SPEC-0993: pictures on findings and decisions — validation, limits, the store, the prompts."""
import json
import os
import subprocess
import threading
from types import SimpleNamespace

import pytest

from nightwright.agentic import attachments as ATT
from nightwright.agentic import collator as CO
from nightwright.agentic import followups as FU
from nightwright.agentic import personas as PS
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R
from nightwright.agentic import schemas as SC
from nightwright.agentic import store as S
from nightwright.agentic.profiles import resolve_profile
from nightwright.agentic import spec_review as SR
from test_agentic_personas import _cfg, _project_cfg, _state
from test_agentic_runner import _capture_run, _req, _result_json

pytestmark = pytest.mark.fast

PNG = b"\x89PNG\r\n\x1a\nbody"
JPG = b"\xff\xd8\xffbody"


@pytest.fixture
def env(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    cfg = {"data_dir": str(tmp_path / "data")}
    state = {"id": "C-1", "project": "Proj", "spec_id": "SPEC-0001", "idea": {"id": "IDEA-7"},
             "repo": {"worktree": str(wt)}}
    return SimpleNamespace(cfg=cfg, state=state, wt=wt, tmp=tmp_path,
                           pdir=ATT.project_dir(cfg, "Proj"))


def _put(env, name, data=PNG):
    p = env.wt / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return name


def _finding(*paths, **kw):
    return {"severity": "major", "title": "T", "suggested_fix": "f", "files": ["a.py"],
            "attachments": [{"path": p} for p in paths], **kw}


def _record(env, answer, run_id="001-conformance_reviewer", **kw):
    return ATT.record(env.cfg, env.state, "conformance_reviewer", run_id, answer, **kw)


def _records(env):
    return [r for r in ATT.read_index(env.pdir) if r.get("owner")]


def _stored(env):
    return sorted(p.name for p in env.pdir.glob("*") if p.suffix in (".png", ".jpg"))


# ---- refusals ---------------------------------------------------------------------------------

def test_each_refusal(env):
    (env.tmp / "outside.png").write_bytes(PNG)
    _put(env, "real/ok.png")
    os.symlink(env.tmp / "outside.png", env.wt / "link.png")
    os.symlink(env.wt / "real", env.wt / "linkdir")
    os.mkfifo(env.wt / "fifo.png")
    (env.wt / "dir.png").mkdir()
    _put(env, "text.png", b"<svg/>")
    _put(env, "big.png", PNG + b"x" * ATT.MAX_FILE_BYTES)
    cases = {str(env.tmp / "outside.png"): "absolute path", "../outside.png": "`..`",
             "": "empty path", "link.png": "symlink", "linkdir/ok.png": "symlink",
             "fifo.png": "not a regular file", "dir.png": "not a regular file",
             "text.png": "not a PNG or JPEG", "big.png": "over 2 MiB",
             "missing.png": "cannot be opened", "a\0b": "cannot be opened"}
    for path, reason in cases.items():
        with pytest.raises(ATT.Refused, match=reason):
            ATT.read_picture(env.wt, path)


def test_content_decides_the_type_and_the_size_limit_is_inclusive(env):
    _put(env, "a.jpg", PNG)
    _put(env, "b.png", JPG)
    _put(env, "max", PNG + b"x" * (ATT.MAX_FILE_BYTES - len(PNG)))
    assert ATT.read_picture(env.wt, "a.jpg")[1:] == ("image/png", ".png")
    assert ATT.read_picture(env.wt, "./b.png")[1:] == ("image/jpeg", ".jpg")
    assert len(ATT.read_picture(env.wt, "max")[0]) == ATT.MAX_FILE_BYTES


def test_per_owner_and_per_run_limits(env):
    names = [_put(env, f"{i}.png", PNG + bytes([i])) for i in range(4)]
    _decisions, note = _record(env, {"findings": [_finding(*names)] + [_finding(*names[:3])] * 4})
    assert [len(r["files"]) for r in _records(env)] == [3, 3, 3, 3, 0]
    assert "over 3 files per finding" in note and "over 12 files per run" in note
    assert len(_stored(env)) == 3


def test_campaign_limit_counts_distinct_bytes(env, monkeypatch):
    monkeypatch.setattr(ATT, "MAX_CAMPAIGN_BYTES", 2 * len(PNG + b"1"))
    a, b, c = (_put(env, f"{n}.png", PNG + n.encode()) for n in "123")
    _record(env, {"findings": [_finding(a, b)]})
    _d, note = _record(env, {"findings": [_finding(a, c)]}, run_id="002")
    assert note.startswith("3.png: over") and note.endswith("per campaign")
    assert [len(r["files"]) for r in _records(env)] == [2, 1]        # `a` again adds no bytes
    env.state["id"] = "C-2"                                           # the limit is per campaign
    assert _record(env, {"findings": [_finding(c)]})[1] is None


# ---- answer shape -----------------------------------------------------------------------------

def test_role_and_text_rules():
    answer = {"findings": [{"attachments": [{"path": "p", "role": "nope", "caption": "c" * 301},
                                            {"path": "q"}]}],
              "decisions": [{"title": "t" * 201, "reason": "r" * 2001}] * 21}
    out, notes = ATT.sanitize(answer)
    files = out["findings"][0]["attachments"]
    assert files[0]["role"] == "evidence" and len(files[0]["caption"]) == 300
    assert "role" not in files[1]
    assert len(out["decisions"]) == 20
    assert (len(out["decisions"][0]["title"]), len(out["decisions"][0]["reason"])) == (200, 2000)
    assert any("unknown `role`" in n for n in notes) and any("cut to 20" in n for n in notes)
    assert len(answer["decisions"]) == 21 and answer["findings"][0]["attachments"][0]["role"] == "nope"


SCHEMAS = [PS.CONFORMANCE_REVIEWER_SCHEMA, PS.TEST_REVIEWER_SCHEMA, PS.ADVERSARIAL_REVIEWER_SCHEMA,
           PS.SPEC_REVIEWER_SCHEMA, PS.reviewer_schema(["x"])]
BAD_EXTRAS = [{"attachments": "p.png"}, {"attachments": [1]}, {"attachments": [{"path": 3}]},
              {"attachments": [{"path": "p", "caption": 1}]},
              {"attachments": [{"path": "p", "role": 1}]}, {"about": "x"}, {"about": [1]},
              {"about": None}, {"metadata": ["U3"]}, {"metadata": None}, {"metadata": "U3"},
              {"metadata": {"part": "U3"}}, {"metadata": {"part": [1]}},
              {"metadata": {"part": [["U3"]]}}, {"metadata": {"part": {"ref": ["U3"]}}}]


def _minimal(schema):
    """The smallest answer `schema` accepts, with one finding."""
    def make(s):
        if "enum" in s:
            return s["enum"][0]
        kind = s.get("type")
        if kind == "object":
            return {k: make(s["properties"][k]) for k in s.get("required", ())}
        return {"array": [], "string": "s", "integer": 1, "boolean": True}[kind]
    out = make(schema)
    if "findings" in schema["properties"]:
        out["findings"] = [make(schema["properties"]["findings"]["items"])]
    return out


@pytest.mark.parametrize("schema", SCHEMAS)
def test_reviewer_schemas_take_the_keys_and_a_wrong_type_never_fails(schema):
    items = schema["properties"]["findings"]["items"]
    assert not {"attachments", "metadata"} & set(items["required"])
    assert "about" not in items["properties"]
    assert items["properties"]["metadata"] == {
        "type": "object", "additionalProperties": {"type": "array", "items": {"type": "string"}}}
    assert "enum" not in items["properties"]["attachments"]["items"]["properties"]["role"]
    good = _minimal(schema)
    assert R._fits(good, schema) and ATT.sanitize(good, schema) == (good, [])
    for extra in [{"attachments": [{"path": "p", "role": "zzz"}], "metadata": {"net": ["VBUS"]}},
                  *BAD_EXTRAS]:
        answer = _minimal(schema)
        answer["findings"][0].update(extra)
        parsed = R.parse_result(json.dumps({"type": "result", "structured_output": answer}), schema,
                                exit_code=0)
        assert parsed["verdict_ok"] and parsed["verdict"] == answer, extra
        if extra in BAD_EXTRAS:
            assert ATT.sanitize(answer, schema)[1], extra
    bad = _minimal(schema)
    del bad["findings"][0]["title"]                      # existing keys are checked as before
    assert not R._fits(bad, schema)


@pytest.mark.parametrize("decisions", ["x", [1], [{"title": 2}], [{"reason": []}],
                                       [{"attachments": {}}]])
def test_implementer_wrong_typed_decisions(decisions):
    answer = {"status": "done", "summary": "s", "decisions": decisions}
    assert R._fits(answer, PS.IMPLEMENTER_SCHEMA)
    assert ATT.sanitize(answer, PS.IMPLEMENTER_SCHEMA)[1]
    assert "decisions" not in PS.IMPLEMENTER_SCHEMA["required"]


# ---- metadata (SPEC-0994) ---------------------------------------------------------------------

def _meta(metadata, **extra):
    out, notes = ATT.sanitize({"findings": [{"metadata": metadata, **extra}]})
    return out["findings"][0].get("metadata"), notes


@pytest.mark.parametrize("n", [64, 128])
def test_many_values_under_one_key_are_all_kept(n):
    values = [f"U{i}" for i in range(n)]
    assert _meta({"part": values}) == ({"part": values}, [])


@pytest.mark.parametrize("given,kept,problem", [
    ({"p": [f"U{i}" for i in range(129)]}, {"p": [f"U{i}" for i in range(128)]},
     "over 128 values"),
    ({f"k{i}": ["v"] for i in range(21)}, {f"k{i}": ["v"] for i in range(20)}, "over 20 keys"),
    ({"k" * 65: ["v"], "k" * 64: ["v"]}, {"k" * 64: ["v"]}, "key over 64"),
    ({"p": ["v" * 201, "v" * 200]}, {"p": ["v" * 200]}, "value over 200"),
    ({"p": ["v" * 201]}, {}, "value over 200"),
    ({"p": "U3", "q": ["a"]}, {"q": ["a"]}, "not a list"),
    ({"p": {"n": ["x"]}}, {}, "not a list"),
    ({"p": [1, "a", ["b"], {"c": 1}]}, {"p": ["a"]}, "not a string"),
])
def test_over_a_limit_or_of_a_wrong_type_is_dropped_with_one_note(given, kept, problem):
    meta, notes = _meta(given)
    assert meta == kept
    assert len(notes) == 1 and problem in notes[0] and notes[0].startswith("finding 0:")


def test_metadata_that_is_not_an_object_is_dropped():
    assert _meta(["U3"]) == (None, ["finding 0: `metadata` is not an object; dropped"])


def test_keys_and_values_are_cleaned_and_merged_without_a_note():
    given = {"ne\x00t": ["a\x07", "b\nc"], "net": ["a", "", "\x00", "d"], "": ["x"],
             "\x01": ["y"], "empty": [], "blank": [""]}
    assert _meta(given) == ({"net": ["a", "b c", "d"]}, [])
    split = {"p": [str(i) for i in range(100)], "p\x00": [str(i) for i in range(100, 130)]}
    meta, notes = _meta(split)                          # the limit holds for the merged key
    assert meta == {"p": [str(i) for i in range(128)]} and "over 128" in notes[0]


def test_an_about_list_in_an_answer_is_the_key_about():
    assert _meta({"net": ["VBUS"]}, about=["U3"])[0] == {"net": ["VBUS"], "about": ["U3"]}
    assert _meta({"about": ["U1"]}, about=["U3", "U1"])[0] == {"about": ["U1", "U3"]}
    out, notes = ATT.sanitize({"decisions": [{"title": "D", "about": ["x" * 201, "y"]}]})
    assert out["decisions"] == [{"title": "D", "metadata": {"about": ["y"]}}]
    assert "over 200" in notes[0]


def test_stripped_and_the_finding_key_ignore_metadata():
    finding = {"title": "T", "files": ["a.py"]}
    answer = {"findings": [{**finding, "metadata": {"n": ["x"]}, "about": ["y"],
                            "attachments": []}], "decisions": [{"title": "D"}]}
    assert ATT.stripped(answer) == {"findings": [finding]}
    assert FU.finding_key("S", "T", ["a.py"]) == \
        FU.finding_key("S", answer["findings"][0]["title"], answer["findings"][0]["files"])


def test_an_implementers_metadata_reaches_the_record_and_the_event(env):
    st = {**env.state, "cost": {"total_usd": 0.0, "by_persona": {}}, "counters": {}}
    values = [f"U{i}" for i in range(64)]
    verdict = {"status": "done", "summary": "s",
               "decisions": [{"title": "D", "reason": "r", "metadata": {"part": values}}]}
    assert R._fits(verdict, PS.IMPLEMENTER_SCHEMA)
    events = dict(Q._record_run(st, "implementer", "001", _result(verdict), 1.0, cfg=env.cfg))
    assert events["agent_decisions"]["decisions"][0]["metadata"] == {"part": values}
    (rec,) = _records(env)
    assert rec["metadata"] == {"part": values} and "about" not in rec
    assert "finding" not in events


def test_a_dropped_value_gives_the_runs_one_info_finding(env):
    st = {**env.state, "cost": {"total_usd": 0.0, "by_persona": {}}, "counters": {}}
    verdict = {"findings": [_finding(metadata={"p": [1, "a"]}),
                            _finding(metadata={"q": "x", "r": ["v" * 201]})]}
    events = Q._record_run(st, "conformance_reviewer", "001", _result(verdict), 1.0, cfg=env.cfg)
    (note,) = [p for e, p in events if e == "finding" and p["title"] == ATT.NOTE_TITLE]
    assert "not a string" in note["detail"]
    assert "not a list" in note["detail"] and "over 200" in note["detail"]


def test_budget_stopped_run_accepts_a_malformed_extra(tmp_path):
    answer = {"status": "done", "summary": "s", "decisions": "oops"}
    events = [{"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "1", "name": "StructuredOutput", "input": answer}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1"}]}},
        {"type": "result", "subtype": "error_max_budget_usd"}]
    (tmp_path / "stream.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    assert R.accepted_answer(tmp_path, PS.IMPLEMENTER_SCHEMA) == answer


# ---- prompts and the folder -------------------------------------------------------------------

@pytest.mark.parametrize("persona", ["implementer", "conformance_reviewer", "test_reviewer",
                                     "adversarial_reviewer", "spec_reviewer", "gate_triager"])
def test_prompt_paragraph(tmp_path, persona):
    cfg, st = _cfg(tmp_path), _state(tmp_path)
    req = PS.build_request(cfg, resolve_profile(cfg), _project_cfg(), st, persona,
                           run_dir=tmp_path / "runs" / f"001-{persona}")
    want = persona != "gate_triager"
    for text in (req.prompt, req.system_append):
        assert (ATT.PROMPT in text) is want
    for needle in ("(optional)", "PNG and JPEG", "2 MiB", "3 files", "12 per run", "20 MiB",
                   "`.nw-attach/`", ".nw-attach/.gitignore", "relative to the worktree",
                   "`metadata`", "each key holds a list of plain strings", "20 keys of 64",
                   "128 values of 200 characters per key", "over these is dropped"):
        assert needle in " ".join(ATT.PROMPT.split()), needle
    assert "`about`" not in ATT.PROMPT


def test_prompt_paragraph_with_an_overridden_template(tmp_path):
    root = tmp_path / "proj"
    (root / ".nw" / "personas").mkdir(parents=True)
    (root / ".nw" / "personas" / "ux.yaml").write_text(
        "schema: nw.persona.v1\nname: ux\nrole: reviewer\ntemplate: ux.md\n")
    (root / ".nw" / "personas" / "ux.md").write_text("Only this text.\n")
    cfg, st = _cfg(tmp_path), _state(tmp_path)
    req = PS.build_request(cfg, resolve_profile(cfg), {**_project_cfg(), "_root": str(root)}, st,
                           "ux", run_dir=tmp_path / "runs" / "001-ux")
    assert "Only this text." in req.prompt and ATT.PROMPT in req.prompt
    assert ATT.PROMPT in req.system_append


def _git(wt, *args):
    return subprocess.run(["git", "-C", str(wt), *args], check=True, capture_output=True,
                          text=True).stdout


def test_setup_folder_ignores_itself(env):
    _git(env.wt, "init", "-q")
    assert ATT.setup_folder(env.wt) is None
    assert (env.wt / ".nw-attach" / ".gitignore").read_text() == "*\n"
    _put(env, ".nw-attach/p.png")
    assert _git(env.wt, "status", "--porcelain", "--untracked-files=all") == ""
    assert ATT.setup_folder(env.wt) is None                 # a correct one is left as it is


@pytest.mark.parametrize("case", ["folder", "file", "folder-is-file", "other-content", "fifo"])
def test_setup_folder_writes_nothing_through_what_an_agent_left(env, case):
    outside = env.tmp / "outside"
    outside.mkdir()
    (outside / ".gitignore").write_text("keep\n")
    folder = env.wt / ".nw-attach"
    if case == "folder":
        folder.symlink_to(outside)
    elif case == "folder-is-file":
        folder.write_text("x")
    else:
        folder.mkdir()
        if case == "file":
            (folder / ".gitignore").symlink_to(outside / ".gitignore")
        elif case == "fifo":
            os.mkfifo(folder / ".gitignore")
        else:
            (folder / ".gitignore").write_text("keep\n")
    assert "nothing written" in ATT.setup_folder(env.wt)
    assert (outside / ".gitignore").read_text() == "keep\n"
    assert sorted(p.name for p in outside.iterdir()) == [".gitignore"]
    if case == "other-content":
        assert (folder / ".gitignore").read_text() == "keep\n"


def test_the_claude_runner_sets_the_folder_up_before_the_agent_starts(tmp_path, monkeypatch):
    calls = _capture_run(monkeypatch, tmp_path, stdout=_result_json())
    req = _req(tmp_path, json_schema=PS.IMPLEMENTER_SCHEMA)
    (req.cwd / ".git").mkdir(parents=True, exist_ok=True)
    R.ClaudeRunner().run(req)
    assert calls["argv"] and (req.cwd / ".nw-attach" / ".gitignore").read_text() == "*\n"


def test_setup_note_reaches_the_record(env):
    run_dir = env.tmp / "run"
    run_dir.mkdir()
    (env.wt / ".git").mkdir()
    (env.wt / ".nw-attach").symlink_to(env.tmp)
    req = SimpleNamespace(json_schema=PS.IMPLEMENTER_SCHEMA, cwd=env.wt, run_dir=run_dir)
    R._setup_attach_folder(req)
    _d, note = _record(env, {"status": "done"}, run_dir=run_dir)
    assert "not a real directory" in note
    assert not (env.tmp / ".gitignore").exists()


def test_setup_is_for_runs_that_list_decisions(env):
    (env.wt / ".git").mkdir()
    R._setup_attach_folder(SimpleNamespace(json_schema=PS.TEST_REVIEWER_SCHEMA, cwd=env.wt,
                                           run_dir=env.tmp))
    assert not (env.wt / ".nw-attach").exists()
    R._setup_attach_folder(SimpleNamespace(json_schema=PS.SPEC_WRITER_SCHEMA, cwd=env.wt,
                                           run_dir=env.tmp))
    assert (env.wt / ".nw-attach" / ".gitignore").read_text() == "*\n"


# ---- store, records, events -------------------------------------------------------------------

def test_record_fields_dedup_idempotence_and_links(env):
    a = _put(env, "d/a.png")
    b = _put(env, "b.png")                                  # equal content
    answer = {"findings": [{**_finding(), "title": "plain"},
                           _finding(a, metadata={"part": ["U3"]}, title="Wrong net")],
              "decisions": [{"title": "D", "reason": "why", "metadata": {"net": ["VBUS"]},
                             "attachments": [{"path": b, "caption": "Before", "role": "before"}]}]}
    del answer["findings"][0]["attachments"]
    decisions, note = _record(env, answer, head="abc", idea="IDEA-7")
    assert note is None
    finding, decision = _records(env)
    sha = finding["files"][0]["sha256"]
    assert _stored(env) == [sha + ".png"] and (env.pdir / f"{sha}.png").read_bytes() == PNG
    assert env.pdir == env.tmp / "data" / "attachments" / "Proj"
    base = {"schema": "nw.attachment.record.v2", "project": "Proj", "campaign": "C-1",
            "idea": "IDEA-7", "spec": "SPEC-0001", "run_id": "001-conformance_reviewer",
            "persona": "conformance_reviewer", "head": "abc"}
    for rec in (finding, decision):
        assert rec["ts"] and {k: rec[k] for k in base} == base
    assert finding == {**base, "ts": finding["ts"], "owner": "finding", "index": 1,
                       "title": "Wrong net", "severity": "major", "metadata": {"part": ["U3"]},
                       "key": FU.finding_key("SPEC-0001", "Wrong net", ["a.py"]),
                       "files": [{"sha256": sha, "type": "image/png", "bytes": len(PNG),
                                  "caption": "", "role": "evidence", "name": "a.png"}]}
    assert (decision["owner"], decision["index"], decision["reason"], decision["metadata"]) == \
        ("decision", 0, "why", {"net": ["VBUS"]})
    assert decisions == [{"title": "D", "reason": "why", "metadata": {"net": ["VBUS"]},
                          "files": [{"sha256": sha, "caption": "Before", "role": "before"}]}]

    (env.wt / b).unlink()                                   # an adopted runner records again
    again, _note = _record(env, answer, head="abc", idea="IDEA-7")
    assert again == decisions and len(_records(env)) == 2
    _record(env, answer, run_id="002")                      # a retried run has its own records
    assert len(_records(env)) == 4

    for _ in range(2):
        ATT.link(env.cfg, env.state, run_id="001-conformance_reviewer", commit="c1")
        ATT.link(env.cfg, env.state, merged="m1")
    ATT.link(env.cfg, env.state, run_id="no-such-run", commit="c2")
    ATT.link(env.cfg, {**env.state, "id": "C-9"}, merged="m2")
    ATT.link(env.cfg, env.state, merged=None)                # a pull-request close
    links = [{k: v for k, v in r.items() if k not in ("ts", "schema")}
             for r in ATT.read_index(env.pdir) if not r.get("owner")]
    assert links == [{"campaign": "C-1", "run_id": "001-conformance_reviewer", "commit": "c1"},
                     {"campaign": "C-1", "merged": "m1"}]


@pytest.mark.parametrize("name,want", [("Meta-Tools", "Meta-Tools"), ("a b/c", "a_b_c"),
                                       ("..", "_none"), (".", "_none"), (None, "_none")])
def test_project_folder_name(env, name, want):
    assert ATT.project_dir(env.cfg, name) == env.tmp / "data" / "attachments" / want


def test_nothing_attached_writes_nothing(env):
    assert _record(env, {"findings": [{"title": "t"}], "status": "done"}) == ([], None)
    assert _record(env, None) == ([], None)
    ATT.link(env.cfg, env.state, merged="m")
    assert not ATT.store_root(env.cfg).exists()


def test_worker_run_reads_no_local_file(env, monkeypatch):
    name = _put(env, "stale.png")
    monkeypatch.setattr(ATT, "read_picture", lambda *a: pytest.fail("read a local path"))
    run_dir = env.tmp / "run"
    ATT.hold(run_dir, None)                                  # an old worker's run folder
    decisions, note = _record(env, {
        "findings": [_finding(name, metadata={"part": ["U3"]})],
        "decisions": [{"title": "D", "reason": "r", "attachments": [{"path": name}]}]},
        worker="box1", run_dir=run_dir)
    assert note == ATT.OLD_WORKER and _stored(env) == []
    assert [(r["files"], r["metadata"]) for r in _records(env)] == \
        [([], {"part": ["U3"]}), ([], {})]
    assert decisions == [{"title": "D", "reason": "r", "metadata": {}, "files": []}]
    assert _record(env, {"findings": [{"title": "t", "metadata": {"n": ["x"]}}]}, "002",
                   worker="box1", run_dir=run_dir)[1] is None      # nothing named, no note


@pytest.mark.parametrize("target", ["_write_file", "_append"])
def test_a_store_write_error_is_one_note(env, monkeypatch, target):
    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(ATT, target, full)
    decisions, note = _record(env, {"decisions": [
        {"title": "D", "reason": "r", "attachments": [{"path": _put(env, "a.png")}]}]})
    assert "No space left" in note and decisions[0]["title"] == "D"


def _result(verdict, **kw):
    return R.RunResult(exit_code=0, timed_out=False, interrupted=False, duration_s=1.0,
                       is_error=False, cost_usd=0.1, verdict=verdict, verdict_ok=True, **kw)


def test_record_run_events(env):
    st = {**env.state, "cost": {"total_usd": 0.0, "by_persona": {}}, "counters": {}}
    verdict = {"status": "done", "decisions": [
        {"title": "D", "reason": "r",
         "attachments": [{"path": _put(env, "a.png")}, {"path": "gone.png"}, {"path": "/x"}]}]}
    events = Q._record_run(st, "implementer", "001-implementer", _result(verdict), 1.0, cfg=env.cfg)
    by_type = {}
    for etype, payload in events:
        by_type.setdefault(etype, []).append(payload)
    (decided,), (note,) = by_type["agent_decisions"], by_type["finding"]
    assert decided["persona"] == "implementer" and decided["run_id"] == "001-implementer"
    assert len(decided["decisions"][0]["files"]) == 1
    assert (note["severity"], note["title"], note["run_id"]) == \
        ("info", "attachment refused", "001-implementer")
    assert "gone.png" in note["detail"] and "/x: absolute path" in note["detail"]
    assert not SC.ledger_problems({"schema": SC.LEDGER_SCHEMA, "ts": "t", "seq": 1,
                                   "campaign": "C-1", "type": "agent_decisions", "by": "tick",
                                   **decided})
    assert events[0][1]["verdict"] == verdict                # the answer is kept as given


def test_a_clean_run_writes_decisions_and_no_finding(env):
    st = {**env.state, "cost": {"total_usd": 0.0, "by_persona": {}}, "counters": {}}
    verdict = {"status": "done", "decisions": [{"title": "D", "reason": "r"}]}
    events = Q._record_run(st, "implementer", "001-implementer", _result(verdict), 1.0, cfg=env.cfg)
    assert [e for e, _p in events] == ["run.end", "cost", "agent_decisions"]
    assert st["counters"] == {}


def test_record_run_reads_the_setup_note_and_the_worker(env):
    run_dir = S.campaign_dir(env.cfg, "C-1") / "runs" / "001-implementer"
    run_dir.mkdir(parents=True)
    (run_dir / ATT.SETUP_NOTE_FILE).write_text("`.nw-attach` is not a real directory")
    st = {**env.state, "cost": {"total_usd": 0.0, "by_persona": {}}, "counters": {}}
    verdict = {"status": "done", "decisions": [
        {"title": "D", "reason": "r", "attachments": [{"path": _put(env, "a.png")}]}]}
    ATT.hold(run_dir, None)
    events = dict(Q._record_run(st, "implementer", "001-implementer",
                                _result(verdict, worker="box1"), 1.0, cfg=env.cfg))
    assert "not a real directory" in events["finding"]["detail"]
    assert ATT.OLD_WORKER in events["finding"]["detail"]
    assert events["agent_decisions"]["decisions"][0]["files"] == [] and _stored(env) == []


def test_the_record_is_indexed_by_the_specs_source_idea(env):
    (env.wt / "s.md").write_text("---\nid: SPEC-0001\nsource_idea: IDEA-42\n---\n")
    del env.state["idea"]
    st = {**env.state, "spec": {"rel_path": "s.md"}, "cost": {"total_usd": 0.0, "by_persona": {}}}
    Q._record_run(st, "implementer", "001", _result({"decisions": [{"title": "D"}]}), 1.0,
                  cfg=env.cfg)
    Q._record_run({**st, "idea": {"id": "IDEA-7"}}, "implementer", "002",
                  _result({"decisions": [{"title": "D"}]}), 1.0, cfg=env.cfg)
    assert [r["idea"] for r in _records(env)] == ["IDEA-42", "IDEA-7"]


@pytest.mark.parametrize("front,want", [
    ('source_idea: "IDEA-42"', "IDEA-42"), ("source_idea: none", None),
    ("source_idea: None", None), ("source_idea: null", None), ('source_idea: "null"', None),
    ('source_idea: ""', None), ("id: SPEC-0001", None), ("- a list", None),
    ("source_idea: [unclosed", None), (None, None)])
def test_the_specs_source_idea_values(env, front, want):
    if front is not None:
        (env.wt / "s.md").write_text(f"---\n{front}\n---\nbody\n")
    assert ATT.attachment_idea({"spec": {"rel_path": "s.md"}}, env.wt) == want
    assert ATT.attachment_idea({}, env.wt) is None            # a campaign without a spec


def test_any_other_error_is_a_note_and_links_never_raise(env, monkeypatch):
    (env.tmp / "data").write_text("not a folder")
    decisions, note = _record(env, {"decisions": [{"title": "D", "reason": "r"}]})
    assert "attachments not recorded" in note and decisions[0]["title"] == "D"
    (env.tmp / "data").unlink()
    _record(env, {"decisions": [{"title": "D", "reason": "r"}]})

    def boom(*a):
        raise OSError("full")
    monkeypatch.setattr(ATT, "_append", boom)
    ATT.link(env.cfg, env.state, merged="m1")                # no exception


def test_missing_worktree(env):
    assert "could not set up" in ATT.setup_folder(env.tmp / "gone")
    env.state["repo"] = {}
    _d, note = _record(env, {"findings": [_finding("a.png")]})
    assert "no worktree" in note


def test_a_torn_index_line_loses_only_itself(env):
    env.pdir.mkdir(parents=True)
    (env.pdir / "index.jsonl").write_text('{"campaign": "C-0", "own')
    _record(env, {"decisions": [{"title": "D"}]})
    assert [r["title"] for r in ATT.read_index(env.pdir)] == ["D"]


def test_recording_waits_for_the_project_lock(env):
    env.pdir.mkdir(parents=True)
    worker = threading.Thread(target=_record, args=(env, {"decisions": [{"title": "D"}]}))
    with S.attachments_lock(env.pdir):
        worker.start()
        worker.join(0.2)
        assert worker.is_alive() and ATT.read_index(env.pdir) == []
    worker.join()
    assert len(_records(env)) == 1


def test_spec_review_document_drops_the_keys():
    verdict = {"verdict": "revise", "size": "s", "findings": [
        {"severity": "major", "title": "T", "suggested_fix": "f",
         "attachments": [{"path": "secret.png"}], "about": ["secret"]}]}
    doc = SR.review_payload("SPEC-0001", "abc", model="m", cost_usd=0.1, verdict=verdict, root=".")
    assert "secret" not in json.dumps(doc) and doc["findings"][0]["title"] == "T"


def test_later_prompts_do_not_carry_the_keys():
    finding = {"severity": "major", "title": "T", "files": ["a.py"]}
    extra = {**finding, "attachments": [{"path": "secret.png"}], "about": ["secret-about"]}
    answer = {"verdict": "fix", "findings": [extra], "decisions": [{"title": "secret"}]}
    assert ATT.stripped(answer) == {"verdict": "fix", "findings": [finding]}
    assert "secret" not in json.dumps(CO.inputs({"conformance_reviewer": answer}))
    assert FU.finding_key("S", extra["title"], extra["files"]) == \
        FU.finding_key("S", finding["title"], finding["files"])
