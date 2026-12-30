"""SPEC-1003: the folder a gate writes pictures to, what is taken from it, how a campaign keeps
them, what a worker's frame may write, and the planned-layout prompt."""
import base64
import hashlib
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright.agentic import attachments as ATT
from nightwright.agentic import gates as G
from nightwright.agentic import personas as PS
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import runner as R
from nightwright.agentic import store as S
from nightwright.agentic import worker as W
from nightwright.agentic.cli_attachments import attachments_group
from nightwright.agentic.profiles import resolve_profile
from test_agentic_gates import CID, _gate, _project, world  # noqa: F401 - `world` is a fixture
from test_attachments import _cfg, _project_cfg, _state

pytestmark = pytest.mark.fast

PNG = b"\x89PNG\r\n\x1a\nbody"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _draw(name="a.png", tag="a"):
    return rf"""printf '\211PNG\r\n\032\n{tag}' > "$NW_GATE_PICTURES/{name}" """


def _shot(tag="a"):
    return b"\x89PNG\r\n\x1a\n" + tag.encode()


def _records(cfg, owner="gate"):
    return [r for r in ATT.read_index(ATT.project_dir(cfg, "demo")) if r.get("owner") == owner]


def _notes(cfg):
    return S.read_ledger(cfg, CID, types=["finding"])


def _run(cfg, st, *gates, seq=1, **kw):
    return G.run_all(_project(*gates), st, cfg, seq=seq, **kw)


def _left(cfg):
    """What stayed under `gates/pictures/`."""
    root = S.gates_dir(cfg, CID) / "pictures"
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []


# ---- the folder -------------------------------------------------------------------------------

def test_a_gate_finds_an_empty_folder_and_never_an_inherited_or_leftover_one(tmp_path,
                                                                            monkeypatch):
    monkeypatch.setenv("NW_GATE_PICTURES", "/inherited")
    leftover = tmp_path / "gates" / "pictures" / "001-g"
    leftover.mkdir(parents=True)
    (leftover / "old.png").write_bytes(PNG)
    cmd = 'echo "$NW_GATE_PICTURES"; test -d "$NW_GATE_PICTURES" && ls -A "$NW_GATE_PICTURES"'
    r = G.run_gate(_gate("g", cmd), tmp_path, {}, tmp_path / "gates" / "001-g.log", {})
    assert r.ok and r.tail == str(leftover)                 # absolute, listed empty
    assert not (tmp_path / "gates" / "pictures").exists()   # nothing written: no folder


def test_a_folder_that_cannot_be_made_leaves_the_variable_unset(tmp_path, monkeypatch):
    monkeypatch.setenv("NW_GATE_PICTURES", "/inherited")
    (tmp_path / "pictures").write_text("in the way")
    r = G.run_gate(_gate("g", 'echo "${NW_GATE_PICTURES-unset}"'), tmp_path, {},
                   tmp_path / "001-g.log", {})
    assert r.ok and r.tail == "unset"


def test_every_attempt_has_its_own_empty_folder_and_all_pictures_are_stored(world):
    cfg, st, wt = world
    for stale in ("001-g.r2", "001-g.ff"):
        d = S.gates_dir(cfg, CID) / "pictures" / stale
        d.mkdir(parents=True)
        (d / "stale.png").write_bytes(_shot("stale"))
    cmd = ('test -z "$(ls -A "$NW_GATE_PICTURES")" || exit 7; '
           'n=$(cat n 2>/dev/null || echo 0); echo $((n+1)) > n; '
           r"""printf '\211PNG\r\n\032\nrun%s' $n > "$NW_GATE_PICTURES/$n.png"; [ $n -ge 1 ]""")
    run = _run(cfg, st, {**_gate("g", cmd), "retries": 1})
    assert run.ok and len(run.results[0].attempts) == 2
    (rec,) = _records(cfg)
    assert [f["name"] for f in rec["files"]] == ["0.png", "1.png"]
    assert _left(cfg) == []


def test_a_failed_first_preludes_picture_is_stored_when_its_failure_is_the_result(world):
    cfg, st, wt = world
    st["last_gate"] = {"results": [{"name": "g", "ok": False,
                                    "summary": {"failing": ["t::a"], "failed": 1,
                                                "errors": 0}}]}
    gate = dict(_gate("g", "exit 9"), failed_first=True, results={"format": "pytest"},
                 retry_cmd=_draw("ff.png") + "; exit 1; : {failing}")
    run = _run(cfg, st, gate, tier="loop")
    assert [a["kind"] for a in run.results[0].attempts] == ["failed-first"]
    assert not run.ok
    (rec,) = _records(cfg)
    assert [f["name"] for f in rec["files"]] == ["ff.png"]
    assert _left(cfg) == []                                 # the `.ff` folder is removed


# ---- keeping a campaign's pictures ------------------------------------------------------------

def test_the_record_holds_the_fields_and_a_second_recording_adds_none(world):
    cfg, st, wt = world
    st["idea"] = {"id": "IDEA-7"}
    gate = _gate("ui", _draw("My shot.png"))
    run = _run(cfg, st, gate, seq=3)
    assert run.ok and run.results[0].ok
    (rec,) = _records(cfg)
    want = {"owner": "gate", "source": f"{CID}/gate-003-ui", "title": "gate ui, run 3",
            "run_id": "gate-003", "persona": None, "head": run.head, "index": 0, "metadata": {},
            "project": "demo", "campaign": CID, "idea": "IDEA-7", "spec": "SPEC-0170"}
    assert {k: rec[k] for k in want} == want
    data = _shot()
    assert rec["files"] == [{"sha256": _sha(data), "type": "image/png", "bytes": len(data),
                             "caption": "My shot.png", "role": "evidence", "name": "My shot.png"}]
    assert (ATT.project_dir(cfg, "demo") / f"{_sha(data)}.png").read_bytes() == data
    assert _left(cfg) == [] and _notes(cfg) == []

    again = S.gates_dir(cfg, CID) / "pictures" / "003-ui"     # an adopted job records again
    again.mkdir(parents=True)
    (again / "My shot.png").write_bytes(data)
    assert ATT.record_gate(cfg, st, "ui", 3, S.gates_dir(cfg, CID)) is None
    assert len(_records(cfg)) == 1


def test_each_refusal_is_one_note_and_changes_nothing(world, tmp_path):
    cfg, st, wt = world
    (tmp_path / "outside.png").write_bytes(PNG)
    big = ATT.MAX_FILE_BYTES + 1
    cmd = ('cd "$NW_GATE_PICTURES"; '
           f'ln -s {tmp_path}/outside.png link.png; mkfifo pipe.png; mkdir sub; '
           'echo text > text.png; '
           r"printf '\211PNG\r\n\032\n' > big.png; "
           f'truncate -s {big} big.png; '
           r"""for i in 10 11 12 13 14 15 16 17 18 19 20 21 22; """
           r"""do printf '\211PNG\r\n\032\n%s' $i > p$i.png; done; cp p10.png p10-copy.png""")
    before = S.read_state(cfg, CID)
    run = _run(cfg, st, _gate("g", cmd))
    assert run.ok and run.results[0].ok and S.read_state(cfg, CID) == before
    (rec,) = _records(cfg)
    assert len(rec["files"]) == ATT.MAX_PER_GATE == 12
    (note,) = _notes(cfg)
    assert (note["severity"], note["persona"], note["title"]) == ("info", "gates",
                                                                "attachment refused")
    for needle in ("link.png: cannot be opened", "pipe.png: not a regular file",
                   "sub: not a regular file", "text.png: not a PNG or JPEG",
                   "big.png: over 2 MiB", "p22.png: over 12 files per gate"):
        assert needle in note["detail"], needle
    assert "copy" not in note["detail"]                     # an equal file is no 13th file
    assert _left(cfg) == []


def test_a_symlinked_gate_folder_is_refused(world, tmp_path):
    cfg, st, wt = world
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "a.png").write_bytes(PNG)
    run = _run(cfg, st, _gate("g", f'rmdir "$NW_GATE_PICTURES"; '
                                   f'ln -s {tmp_path}/elsewhere "$NW_GATE_PICTURES"'))
    assert run.ok and _records(cfg) == []
    (note,) = _notes(cfg)
    assert "is a symlink" in note["detail"]
    assert (tmp_path / "elsewhere" / "a.png").exists()      # only the link is removed


def test_the_limit_per_gate_counts_the_files_of_every_attempt(tmp_path):
    for folder, tags in (("001-g", range(7)), ("001-g.r1", range(7, 13))):
        d = tmp_path / "pictures" / folder
        d.mkdir(parents=True)
        for i in tags:
            (d / f"p{i:02}.png").write_bytes(_shot(str(i)))
    files, notes = ATT.read_gate_pictures(tmp_path, "001-g")
    assert len(files) == 12 and notes == ["p12.png: over 12 files per gate"]


def test_names_are_cleaned_and_two_that_clean_to_one_are_both_kept(tmp_path):
    folder = tmp_path / "pictures" / "001-g"
    folder.mkdir(parents=True)
    for name, tag in (("\x01", "0"), ("a\x01.png", "1"), ("a.png", "2")):
        (folder / name).write_bytes(_shot(tag))
    files, notes = ATT.read_gate_pictures(tmp_path, "001-g")
    assert notes == [] and [f["name"] for f in files] == ["picture.png", "a.png", "2-a.png"]


def test_gate_and_agent_campaign_limits_are_apart(world, monkeypatch):
    cfg, st, wt = world
    size = len(_shot("a"))
    monkeypatch.setattr(ATT, "MAX_GATE_BYTES", size)
    monkeypatch.setattr(ATT, "MAX_CAMPAIGN_BYTES", size)
    (wt / "agent.png").write_bytes(_shot("x"))
    answer = {"decisions": [{"title": "D", "reason": "r",
                             "attachments": [{"path": "agent.png"}]}]}
    assert ATT.record(cfg, st, "implementer", "001-implementer", answer)[1] is None
    _run(cfg, st, _gate("g", _draw()))                      # the agent's file does not count
    assert len(_records(cfg)) == 1 and _notes(cfg) == []
    _run(cfg, st, _gate("g", _draw(tag="a")), seq=2)        # the same bytes are within the limit
    _run(cfg, st, _gate("g", _draw(tag="b")), seq=3)        # other bytes are over it
    assert [r["run_id"] for r in _records(cfg)] == ["gate-001", "gate-002"]
    (note,) = _notes(cfg)
    assert "of gate pictures per campaign" in note["detail"]
    # nor do gate files for an agent: new bytes, under a limit that only fits without the two
    # gate files already stored
    monkeypatch.setattr(ATT, "MAX_CAMPAIGN_BYTES", 2 * size)
    (wt / "other.png").write_bytes(_shot("y"))
    answer = {"decisions": [{"title": "E", "reason": "r",
                             "attachments": [{"path": "other.png"}]}]}
    assert ATT.record(cfg, st, "implementer", "002-implementer", answer)[1] is None
    assert [f["sha256"] for r in _records(cfg, "decision") for f in r["files"]] \
        == [_sha(_shot("x")), _sha(_shot("y"))]


def test_a_store_error_keeps_the_folder_and_notes_it(world):
    cfg, st, wt = world
    store = ATT.store_root(cfg)
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("not a folder")
    run = _run(cfg, st, _gate("g", _draw()))
    assert run.ok and run.results[0].ok
    (note,) = _notes(cfg)
    assert "attachments not recorded" in note["detail"]
    assert "pictures are kept in" in note["detail"] and "001-g" in note["detail"]
    assert _left(cfg) == ["001-g", "001-g/a.png"]


@pytest.mark.parametrize("case", ["gatejob", "interrupted", "yielded"])
def test_nothing_is_stored_for_a_gate_job_or_a_run_cut_short(world, case):
    cfg, st, wt = world
    folder = S.gates_dir(cfg, CID) / "pictures" / "001-g"
    folder.mkdir(parents=True)
    (folder / "a.png").write_bytes(PNG)
    result = G.GateResult("g", True, True, 0, False, 1.0, "gates/001-g.log", "")
    run = G.GateRun(1, True, (result,), "", 1.0, interrupted=case == "interrupted",
                    yielded={"code": "x"} if case == "yielded" else None)
    G._keep_pictures(cfg, {**st, "id": "GATEJOB-0001"} if case == "gatejob" else st, run)
    assert not ATT.store_root(cfg).exists() and (folder / "a.png").exists()


def test_gate_records_are_listed_as_attached(world):
    cfg, st, wt = world
    _run(cfg, st, _gate("g", _draw()))
    got = ATT.for_campaign(cfg, st)
    assert got["findings"] == [] and got["decisions"] == []
    (entry,) = got["attached"]
    assert (entry["source"], entry["title"]) == (f"{CID}/gate-001-g", "gate g, run 1")
    assert [f["sha256"] for f in entry["files"]] == [_sha(_shot())]
    r = CliRunner().invoke(attachments_group, ["list", "--campaign", CID], obj=cfg,
                           catch_exceptions=False)
    assert r.exit_code == 0 and f"{CID}/gate-001-g" in r.output


# ---- what a worker sends ----------------------------------------------------------------------

def _frame(**extra):
    return {"result": {"name": "g", "required": True, "ok": True, "exit_code": 0,
                       "timed_out": False, "duration_s": 1.0, "cmd": "c", "cwd": ".",
                       "log": "x", "tail": ""},
            "files": {}, **extra}


def _entry(folder="001-g", name="a.png", data=PNG):
    return {"folder": folder, "name": name, "data": base64.b64encode(data).decode("ascii")}


def _take(tmp_path, frame, **kw):
    gates = tmp_path / "gates"
    r = RG._take_gate(frame, gates, 1, {"g"}, **kw)
    assert r.ok and r.name == "g"
    root = gates / "pictures"
    written = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()) \
        if root.exists() else []
    refused = root / "001-g.refused"
    return written, refused.read_text() if refused.is_file() else ""


def test_a_frame_writes_the_pictures_of_this_gates_folders(tmp_path):
    frame = _frame(pictures=[_entry(), _entry("001-g.ff"), _entry("001-g.r2")],
                   picture_notes=["x.png: not a PNG or JPEG file"])
    written, refused = _take(tmp_path, frame)
    assert written == ["001-g.ff/a.png", "001-g.r2/a.png", "001-g.refused", "001-g/a.png"]
    assert refused == "x.png: not a PNG or JPEG file\n"


@pytest.mark.parametrize("entry", [
    _entry("002-g"), _entry("001-gx"), _entry("001-g/.."), _entry("../001-g"),
    _entry(name="../a.png"), _entry(name="/tmp/a.png"), _entry(name=".."), _entry(name=""),
    _entry(name="a\0b"), _entry(name="n" * 201), _entry(name="\u00e9" * 200),
    _entry(name="\ud800.png"), _entry(data=b"text"),
    _entry(data=PNG + b"0" * ATT.MAX_FILE_BYTES), {**_entry(), "data": "!!"},
    {**_entry(), "data": 3}, {**_entry(), "name": None}, {"folder": "001-g"}, "x", None])
def test_a_bad_picture_entry_is_a_refusal_line_and_writes_nothing(tmp_path, entry):
    written, refused = _take(tmp_path, _frame(pictures=[entry]))
    assert written == ["001-g.refused"] and len(refused.splitlines()) == 1
    assert not list(tmp_path.rglob("*.png"))


@pytest.mark.parametrize("extra", [{"pictures": "x"}, {"pictures": {"a": 1}},
                                   {"picture_notes": "x"}, {"picture_notes": [1]}])
def test_wrong_typed_picture_keys_are_not_a_remote_failure(tmp_path, extra):
    written, refused = _take(tmp_path, _frame(**extra))
    assert written == ["001-g.refused"] and refused


def test_a_frame_takes_at_most_twelve_pictures(tmp_path):
    entries = [_entry(name=f"{i:02}.png", data=PNG + bytes([i])) for i in range(13)]
    written, refused = _take(tmp_path, _frame(pictures=entries))
    assert len(written) == 13 and "12.png: over 12 files per gate" in refused


def test_a_frame_without_the_keys_or_already_applied_writes_no_picture(tmp_path):
    assert _take(tmp_path, _frame()) == ([], "")
    assert _take(tmp_path, _frame(pictures=[_entry()]), write=False) == ([], "")
    assert not (tmp_path / "gates" / "pictures").exists()


def test_a_worker_sends_the_accepted_files_and_the_refusals(tmp_path):
    assert W.gate_pictures(tmp_path, "001-g") == {}
    for folder, name in (("001-g.r1", "b.png"), ("001-g.ff", "z.png"), ("001-g", "a.png"),
                         ("001-other", "o.png")):
        d = tmp_path / "pictures" / folder
        d.mkdir(parents=True)
        (d / name).write_bytes(PNG + name.encode())
    (tmp_path / "pictures" / "001-g" / "bad.png").write_text("no")
    got = W.gate_pictures(tmp_path, "001-g")
    assert [(e["folder"], e["name"]) for e in got["pictures"]] == [
        ("001-g.ff", "z.png"), ("001-g", "a.png"), ("001-g.r1", "b.png")]
    assert base64.b64decode(got["pictures"][1]["data"]) == PNG + b"a.png"
    assert got["picture_notes"] == ["bad.png: not a PNG or JPEG file"]


def test_a_workers_refusals_reach_the_campaigns_note(world, tmp_path):
    cfg, st, wt = world
    gates = S.gates_dir(cfg, CID)
    ATT.hold_gate_pictures(gates, "001-g", None, ["x.png: over 2 MiB"])
    assert "x.png: over 2 MiB" in ATT.record_gate(cfg, st, "g", 1, gates)
    assert _left(cfg) == [] and _records(cfg) == []


def test_many_worker_refusals_never_drop_an_accepted_picture(tmp_path):
    written, refused = _take(tmp_path, _frame(pictures=[_entry()], picture_notes=["n"] * 150))
    assert "001-g/a.png" in written and len(refused.splitlines()) == 100


def _leftover(cfg):
    for name in ("001-g", "002-g"):
        d = S.gates_dir(cfg, CID) / "pictures" / name
        d.mkdir(parents=True)
        (d / "a.png").write_bytes(PNG)


@pytest.mark.parametrize("path", ["crash", "lost", "requeued", "detached",
                                  "adopted"])
def test_every_way_a_remote_runs_files_go_takes_its_pictures(world, monkeypatch, path):
    cfg, st, wt = world
    _leftover(cfg)
    rec = {"job_id": "J-1", "worker": "box", "campaign": CID, "gates": ["g"]}
    if path == "crash":             # SPEC-0342: a lost record whose next attempt never ran
        monkeypatch.setattr(G, "_retry", lambda *a, **kw: G.GateRun(1, True, (), "", 0.0))
        G.run_all(_project(_gate("g", "true")), st, cfg, seq=1, lost=rec)
    elif path == "lost":
        RG._give_up(cfg, CID, None, rec, 1, "gone", count=False)
    elif path == "detached":        # a run without a campaign, e.g. `nw gate run`
        with pytest.raises(RG.RemoteFailure):
            RG.run_detached("box", {"gates": []}, st, cfg, 1, S.gates_dir(cfg, CID))
    elif path == "adopted":         # one the next runner took over: the sentinel, a cadence job
        with pytest.raises(RG.RemoteFailure):
            RG.adopt_standalone({**rec, "seq_or_run": 1,
                                 "logs_dir": str(S.gates_dir(cfg, CID))}, cfg)
    else:
        job = RG._Job(cfg, {"name": "box"}, rec, _project(_gate("g", "true")), 1)
        job.feed({"type": "attempt", "n": 1})
    assert _left(cfg) == ["002-g", "002-g/a.png"]


def test_a_file_that_cannot_be_stored_keeps_the_folder(world, monkeypatch):
    cfg, st, wt = world

    def full(dest, data):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(ATT, "_write_file", full)
    run = _run(cfg, st, _gate("g", _draw()))
    assert run.ok and _records(cfg) == []
    (note,) = _notes(cfg)
    assert "a.png: could not be stored: No space left" in note["detail"]
    assert "pictures are kept in" in note["detail"]
    assert _left(cfg) == ["001-g", "001-g/a.png"]


def test_an_error_while_recording_never_changes_the_run(world, monkeypatch):
    cfg, st, wt = world

    def broken(*a, **kw):
        raise RuntimeError("boom")
    monkeypatch.setattr(ATT, "record_gate", broken)
    before = S.read_state(cfg, CID)
    run = _run(cfg, st, _gate("g", _draw()))
    assert run.ok and run.results[0].ok and S.read_state(cfg, CID) == before


def test_dropping_a_failed_runs_pictures_leaves_other_runs(tmp_path):
    for name in ("001-g", "001-g.r1", "002-g"):
        (tmp_path / "pictures" / name).mkdir(parents=True)
    (tmp_path / "pictures" / "001-g.refused").write_text("x")
    ATT.drop_run_pictures(tmp_path, 1)
    assert [p.name for p in (tmp_path / "pictures").iterdir()] == ["002-g"]


# ---- planned layout pictures ------------------------------------------------------------------

def test_a_spec_writer_may_list_decisions():
    answer = {"status": "written", "summary": "s", "decisions": [
        {"title": "Plan", "reason": "r", "attachments": [{"path": "p.png", "role": "proposed"}]}]}
    assert PS.SPEC_WRITER_SCHEMA["properties"]["decisions"] == ATT.DECISIONS_PROPERTY
    assert "decisions" not in PS.SPEC_WRITER_SCHEMA["required"]
    parsed = R.parse_result(json.dumps({"type": "result", "structured_output": answer}),
                            PS.SPEC_WRITER_SCHEMA, exit_code=0)
    assert parsed["verdict_ok"] and parsed["verdict"] == answer
    assert ATT.sanitize(answer, PS.SPEC_WRITER_SCHEMA) == (answer, [])


@pytest.mark.parametrize("persona,asked", [
    ("spec_writer", True), ("implementer", True), ("spec_reviewer", False),
    ("conformance_reviewer", False), ("test_reviewer", False), ("adversarial_reviewer", False)])
def test_who_is_asked_for_a_planned_layout_picture(tmp_path, persona, asked):
    req = PS.build_request(_cfg(tmp_path), resolve_profile(_cfg(tmp_path)), _project_cfg(),
                           _state(tmp_path), persona, run_dir=tmp_path / "runs" / "001-p")
    for text in (req.prompt, req.system_append):
        assert (ATT.LAYOUT_PROMPT in text) is asked
    flat = " ".join(ATT.LAYOUT_PROMPT.split())
    for needle in ("before a layout changes", "`proposed`", "`before`",
                   "before editing the layout", "do not wait for approval"):
        assert needle in flat, needle
    assert "an implementer or spec writer may list `decisions`" in " ".join(ATT.PROMPT.split())


def test_the_spec_writer_may_add_pictures_beside_the_spec():
    assert "Edit only the spec file you are\ntold to (new pictures under `.nw-attach/` aside)." \
        in PS.SPEC_WRITER_INVARIANT


def test_the_contract_and_the_map_name_gate_pictures():
    root = Path(__file__).resolve().parent.parent
    doc = (root / "docs/product/loop/profiles-and-gates.md").read_text(encoding="utf-8")
    for needle in ("`NW_GATE_PICTURES`", "PNG or JPEG files directly into it",
                   "variable is unset"):
        assert needle in " ".join(doc.split()), needle
    tests = (root / "docs/specs/map/tests.yaml").read_text(encoding="utf-8")
    assert "Attachments: saves gate pictures" in tests
