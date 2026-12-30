"""SPEC-0995: the pictures of a persona run on a worker are sent back, held and stored."""
import base64
import hashlib
import json
from types import SimpleNamespace

import pytest

from nightwright.agentic import attachments as ATT
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_jobs as RJ
from nightwright.agentic import remote_personas as RPS
from nightwright.agentic import runner as R
from nightwright.agentic import store as S
from nightwright.agentic import workers as WK
from remote_support import _git, _remote, _req, _world, _write_script
from test_remote_gates import CID
from test_remote_gates import _short_runtime_dir  # noqa: F401  (autouse fixture)
from test_remote_personas import _adopt, _ctx, _start

pytestmark = pytest.mark.remote

PNG = b"\x89PNG\r\n\x1a\nbody"
JPG = b"\xff\xd8\xffbody"
RUN = "001-implementer"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _png(n, size=16):
    """A distinct PNG of `size` bytes."""
    head = PNG + str(n).encode()
    return head + b"\0" * max(0, size - len(head))


def _answer(*paths, decision=()):
    out = {"summary": "did it",
           "findings": [{"severity": "major", "title": "T", "suggested_fix": "f",
                         "files": ["a.txt"], "attachments": [{"path": p} for p in paths]}]}
    if decision:
        out["decisions"] = [{"title": "D", "reason": "r",
                             "attachments": [{"path": p} for p in decision]}]
    return out


def _writer(answer, *shell):
    return [{"edits": [{"path": "c.txt", "write": "c\n"}],
             "shell": ["mkdir -p .nw-attach", "printf '*\\n' > .nw-attach/.gitignore",
                       r"printf '\211PNG\r\n\032\nworker' > .nw-attach/p.png", *shell],
             "verdict": answer, "cost_usd": 0.5}]


SHOT = b"\x89PNG\r\n\x1a\nworker"               # what `_writer` draws on the worker
LOCAL = b"\x89PNG\r\n\x1a\ncoordinator"         # the same name in the coordinator's worktree


def _local_copy(w, data=LOCAL, name=".nw-attach/p.png"):
    p = w.repo / name
    p.parent.mkdir(parents=True, exist_ok=True)
    (p.parent / ".gitignore").write_text("*\n")
    p.write_bytes(data)


def _records(w):
    return [r for r in ATT.read_index(ATT.project_dir(w.cfg, "demo")) if r.get("owner")]


def _stored(w):
    return sorted(p.stem for p in ATT.project_dir(w.cfg, "demo").glob("*")
                  if p.suffix in (".png", ".jpg"))


def _events(w, state, result, persona="implementer", run_id=RUN):
    st = {**state, "cost": {"total_usd": 0.0, "by_persona": {}}, "counters": {}}
    return Q._record_run(st, persona, run_id, result, 1.0, cfg=w.cfg)


def _run(tmp_path, entries, *, persona="implementer", read_only=False):
    script = _write_script(tmp_path / "worker.json", entries)
    w = _world(tmp_path)
    _remote(w, script)
    _local_copy(w)
    run_id = f"001-{persona}"
    req = _req(w, run_id, persona=persona, read_only=read_only)
    st = S.read_state(w.cfg, CID)
    rr = R.RemoteRunner(w.cfg, st, WK.load(w.cfg)[0],
                        local=R.FakeRunner(_write_script(tmp_path / "local.json", [])))
    return w, st, req, rr.run(req)


# ---- over the loopback worker ----------------------------------------------------------------

@pytest.mark.parametrize("persona,read_only", [("implementer", False),
                                              ("conformance_reviewer", True)])
def test_pictures_of_a_worker_run_are_stored_and_indexed(tmp_path, persona, read_only):
    answer = _answer(".nw-attach/p.png", "a.txt", decision=[".nw-attach/p.png"])
    w, st, req, result = _run(tmp_path, _writer(answer), persona=persona, read_only=read_only)
    assert result.worker == "box" and result.verdict == answer and not result.is_error
    held = req.run_dir / ATT.HELD_DIR
    assert [p.name for p in held.iterdir()] == [_sha(SHOT)]
    events = _events(w, st, result, persona, req.run_dir.name)
    assert _stored(w) == [_sha(SHOT)]                          # not the coordinator's file
    finding, decision = _records(w)
    entry = {"sha256": _sha(SHOT), "type": "image/png", "bytes": len(SHOT), "caption": "",
             "role": "evidence", "name": "p.png"}
    assert finding["files"] == [entry] and decision["files"] == [entry]
    assert finding["run_id"] == req.run_dir.name and finding["persona"] == persona
    assert finding["campaign"] == CID and finding["spec"] == "SPEC-0900" and finding["head"]
    listed = dict(events)["agent_decisions"]["decisions"]
    assert listed[0]["files"] == [{"sha256": _sha(SHOT), "caption": "", "role": "evidence"}]
    note = [p["detail"] for e, p in events
            if e == "finding" and p["title"] == ATT.NOTE_TITLE]
    assert note == ["a.txt: refused on the worker: not a PNG or JPEG file"]
    assert not held.exists() and (req.run_dir / ATT.HELD_FILE).is_file()


def test_the_workers_setup_note_reaches_the_coordinator(tmp_path):
    entries = [{"verdict": _answer(), "cost_usd": 0.0}]
    # the setup runs before the agent: a committed file in the way is what it refuses
    script = _write_script(tmp_path / "worker.json", entries)
    w = _world(tmp_path)
    _remote(w, script)
    (w.repo / ".nw-attach").write_text("in the way\n")
    _git(w.repo, "add", "-f", ".nw-attach")
    _git(w.repo, "commit", "-q", "-m", "block the folder")
    req = _req(w, read_only=True, json_schema={          # setup is for schemas with decisions
        "type": "object", "required": ["summary"], "properties": {"decisions": {"type": "array"}}})
    st = S.read_state(w.cfg, CID)
    result = R.RemoteRunner(w.cfg, st, WK.load(w.cfg)[0]).run(req)
    assert result.worker == "box"
    note = dict(_events(w, st, result))["finding"]["detail"]
    assert "`.nw-attach` is not a real directory" in note


@pytest.mark.parametrize("fault", ["malformed value", "failed write", "no key (old worker)"])
def test_a_fault_on_the_coordinator_changes_no_run_result(tmp_path, monkeypatch, fault):
    if fault != "failed write":
        real = RPS._finish

        def finish(rr, req, hooks, rec, frame):
            frame = {k: v for k, v in frame.items() if k != "attachments"}
            if fault == "malformed value":
                frame["attachments"] = "junk"
            return real(rr, req, hooks, rec, frame)
        monkeypatch.setattr(RPS, "_finish", finish)
    else:
        def fail(*a):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(ATT, "_write_atomic", fail)
    answer = _answer(".nw-attach/p.png")
    w, st, req, result = _run(tmp_path, _writer(answer))
    assert result.worker == "box" and result.verdict == answer and result.verdict_ok
    assert not result.is_error and not result.writeback_failed
    assert (w.repo / "c.txt").read_text() == "c\n"
    events = _events(w, st, result)
    assert [e for e, _p in events] == ["run.end", "cost", "finding", "finding"]
    assert events[-1][1]["severity"] == "info" and events[-1][1]["title"] == ATT.NOTE_TITLE
    if fault == "no key (old worker)":
        assert events[-1][1]["detail"] == ATT.OLD_WORKER and _stored(w) == []


def test_a_new_worker_sends_the_key_without_an_answer(tmp_path, monkeypatch):
    seen = []
    real = ATT.hold
    monkeypatch.setattr(ATT, "hold", lambda d, sent: seen.append(sent) or real(d, sent))
    _w, _st, _req_, result = _run(tmp_path, [{"cost_usd": 0.0}])
    assert result.worker == "box" and result.verdict is None
    assert seen == [{"paths": {}, "blobs": {}, "notes": []}]


# ---- pack --------------------------------------------------------------------------------------

@pytest.fixture
def tree(tmp_path):
    t, run_dir = tmp_path / "tree", tmp_path / "run"
    t.mkdir()
    run_dir.mkdir()

    def put(name, data=PNG):
        p = t / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return name
    return SimpleNamespace(path=t, run_dir=run_dir, put=put, tmp=tmp_path)


def test_pack_refusals(tree):
    (tree.tmp / "out.png").write_bytes(PNG)
    (tree.path / "link.png").symlink_to(tree.tmp / "out.png")
    tree.put("t.png", b"text")
    tree.put("big.png", _png(0, ATT.MAX_FILE_BYTES + 1))
    for path, why in [(str(tree.tmp / "out.png"), "absolute"), ("../out.png", "`..`"),
                      ("link.png", "symlink"), ("t.png", "not a PNG"), ("big.png", "over 2 MiB"),
                      ("gone.png", "cannot be opened")]:
        sent = ATT.pack(tree.path, _answer(path), tree.run_dir)
        assert why in sent["paths"][path]["refused"] and sent["blobs"] == {}, path


def test_pack_limits_and_equal_files_once(tree, monkeypatch):
    names = [tree.put(f"{i}.png", _png(i)) for i in range(16)]
    findings = [{"attachments": [{"path": p} for p in names[i:i + 4]]} for i in range(0, 16, 4)]
    sent = ATT.pack(tree.path, {"findings": findings}, tree.run_dir)
    # 3 of each owner, 12 of the run: `3.png`, `7.png`, `11.png`, `15.png` are over the first
    assert sorted(sent["paths"]) == sorted(n for i, n in enumerate(names) if i % 4 != 3)
    assert len(sent["blobs"]) == 12
    more = ATT.pack(tree.path, {"findings": findings + [{"attachments": [{"path": "3.png"}]}]},
                    tree.run_dir)
    assert "3.png" not in more["paths"]                        # over 12 per run

    same = [tree.put("s1.png"), tree.put("s2.png")]
    sent = ATT.pack(tree.path, _answer(*same, decision=same), tree.run_dir)
    assert sent["blobs"] == {_sha(PNG): _b64(PNG)}
    assert sent["paths"] == {p: {"sha256": _sha(PNG)} for p in same}

    monkeypatch.setattr(ATT, "MAX_SENT_BYTES", 40)             # distinct bytes, inclusive
    a, b, c = (tree.put(f"c{i}.png", _png(f"c{i}", 20)) for i in range(3))
    sent = ATT.pack(tree.path, _answer(a, b, c, decision=[a]), tree.run_dir)
    assert len(sent["blobs"]) == 2 and "over" in sent["paths"][c]["refused"]
    assert sent["paths"][a] == {"sha256": _sha(_png("c0", 20))}


def test_pack_setup_note_and_nothing_to_send(tree):
    assert ATT.pack(tree.path, {"summary": "x"}, tree.run_dir) == \
        {"paths": {}, "blobs": {}, "notes": []}
    (tree.run_dir / ATT.SETUP_NOTE_FILE).write_text("could not set up `.nw-attach`")
    assert ATT.pack(tree.path, {}, tree.run_dir)["notes"] == ["could not set up `.nw-attach`"]


def test_a_packing_error_is_a_note(tree, monkeypatch):
    def boom(*a):
        raise RuntimeError("boom")
    monkeypatch.setattr(ATT, "read_picture", boom)
    sent = ATT.pack(tree.path, _answer("p.png"), tree.run_dir)
    assert sent["notes"] == ["the pictures could not be packed: RuntimeError: boom"]


def test_a_packing_error_does_not_change_the_job_result(tmp_path, monkeypatch):
    # the worker process: a `sitecustomize` there makes `read_picture` raise while packing
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(
        "import nightwright.agentic.attachments as A\n"
        "def boom(*a):\n    raise RuntimeError('boom')\n"
        "A.read_picture = boom\n")
    monkeypatch.setenv("PYTHONPATH", str(site))
    w, st, req, result = _run(tmp_path, _writer(_answer(".nw-attach/p.png")))
    assert result.worker == "box" and not result.is_error and result.verdict_ok
    assert (w.repo / "c.txt").read_text() == "c\n"
    assert "could not be packed: RuntimeError: boom" in \
        dict(_events(w, st, result))["finding"]["detail"]


# ---- hold and record ---------------------------------------------------------------------------

@pytest.fixture
def env(tmp_path):
    wt, run_dir = tmp_path / "wt", tmp_path / "run"
    wt.mkdir()
    cfg = {"data_dir": str(tmp_path / "data")}
    state = {"id": CID, "project": "demo", "spec_id": "SPEC-0900", "repo": {"worktree": str(wt)}}

    def record(answer, run_id=RUN, **kw):
        kw.setdefault("worker", "box")
        return ATT.record(cfg, state, "implementer", run_id, answer, run_dir=run_dir, **kw)
    return SimpleNamespace(cfg=cfg, state=state, wt=wt, run_dir=run_dir, tmp=tmp_path,
                           held=run_dir / ATT.HELD_DIR, record=record)


def _sent(files: dict, **kw):
    """What `pack` sends for `{path: bytes}`."""
    return {"paths": {p: {"sha256": _sha(d)} for p, d in files.items()},
            "blobs": {_sha(d): _b64(d) for d in files.values()}, "notes": [], **kw}


def _doc(env):
    return json.loads((env.run_dir / ATT.HELD_FILE).read_text())


def test_held_names_are_computed_checksums(env):
    ATT.hold(env.run_dir, {"paths": {"a.png": {"sha256": "../../escaped"}},
                           "blobs": {"../../escaped": _b64(PNG), "not-a-checksum": _b64(JPG)}})
    assert sorted(p.name for p in env.held.iterdir()) == sorted([_sha(PNG), _sha(JPG)])
    assert not (env.tmp / "escaped").exists()
    assert _doc(env)["notes"] == ["checksum mismatch for 2 file(s) from the worker"]
    note = env.record(_answer("a.png"))[1]
    assert "a.png: checksum mismatch" in note and _stored(env) == []


@pytest.mark.parametrize("sent,why", [
    ("text", "`attachments` value is not an object"),
    ([1], "`attachments` value is not an object"),
    ({"paths": []}, "`paths` value has the wrong type"),
    ({"blobs": "x"}, "`blobs` value has the wrong type"),
    ({"notes": {}}, "`notes` value has the wrong type"),
    ({"notes": [1]}, "a worker note is not a string"),
    ({"paths": {"a.png": 3}}, "a.png: a malformed entry"),
    ({"blobs": {"k": 5}}, "not valid base64"),
    ({"blobs": {"k": "@@@"}}, "not valid base64"),
    ({"blobs": {"k": "é"}}, "not valid base64"),
])
def test_a_malformed_value_is_a_note(env, sent, why):
    ATT.hold(env.run_dir, sent)
    note = env.record(_answer("a.png"))[1]
    assert why in note and _records(env)[0]["files"] == []


def test_hold_limits(env, monkeypatch):
    big = _png(0, ATT.MAX_FILE_BYTES + 1)
    huge = _png(1, ATT.MAX_FILE_BYTES + 100)
    exact = _png(2, ATT.MAX_FILE_BYTES)
    ATT.hold(env.run_dir, _sent({"big.png": big, "huge.png": huge, "exact.png": exact}))
    assert [p.name for p in env.held.iterdir()] == [_sha(exact)]
    assert "2 file(s) from the worker are over" in _doc(env)["notes"][0]

    ATT.drop_held(env.run_dir)
    ATT.hold(env.run_dir, _sent({f"{i}.png": _png(i) for i in range(13)}))
    assert len(list(env.held.iterdir())) == 12 and "1 file(s)" in _doc(env)["notes"][0]

    ATT.drop_held(env.run_dir)
    monkeypatch.setattr(ATT, "MAX_SENT_BYTES", 40)
    ATT.hold(env.run_dir, _sent({f"{i}.png": _png(i, 20) for i in range(3)}))
    assert len(list(env.held.iterdir())) == 2


def test_record_checks_the_held_content_again(env):
    files = {"text.png": b"plain text", "jpg.png": JPG, "swap.png": _png(1),
             "big.png": _png(2)}
    ATT.hold(env.run_dir, _sent(files))
    (env.held / _sha(files["swap.png"])).write_bytes(_png(3))          # not its checksum
    (env.held / _sha(files["big.png"])).write_bytes(_png(4, ATT.MAX_FILE_BYTES + 1))
    note = env.record(_answer("text.png", "jpg.png", decision=["swap.png", "big.png",
                                                              "never.png"]))[1]
    assert "text.png: not a PNG or JPEG file" in note
    assert "swap.png: checksum mismatch" in note and "big.png: over 2 MiB" in note
    assert "never.png: not sent by the worker" in note
    finding, decision = _records(env)
    assert [f["type"] for f in finding["files"]] == ["image/jpeg"]     # by content, not name
    assert decision["files"] == [] and _stored(env) == [_sha(JPG)] and not env.held.exists()


def test_a_named_file_is_never_read_from_the_worktree(env):
    (env.wt / "a.png").write_bytes(PNG)
    ATT.hold(env.run_dir, {"paths": {}, "blobs": {}, "notes": ["setup refused"]})
    note = env.record(_answer("a.png"))[1]
    assert note == "setup refused; a.png: not sent by the worker" and _stored(env) == []


def test_limits_apply_against_the_coordinators_index(env, monkeypatch):
    monkeypatch.setattr(ATT, "MAX_CAMPAIGN_BYTES", 40)
    old, new = _png("old", 30), _png("new", 20)
    ATT.hold(env.run_dir, _sent({"old.png": old}))
    env.record(_answer("old.png"), "000-implementer")
    ATT.hold(env.run_dir, _sent({"new.png": new, "old.png": old}))
    note = env.record(_answer("new.png", "old.png"))[1]
    assert "new.png: over" in note and "per campaign" in note and _stored(env) == [_sha(old)]


def test_per_owner_and_per_run_limits_of_held_files(env):
    files = {f"{i}.png": _png(i) for i in range(12)}
    ATT.hold(env.run_dir, _sent(files))
    names = list(files)
    findings = [{"attachments": [{"path": p} for p in names[i:i + 4]]} for i in (0, 4, 8)]
    findings += [{"attachments": [{"path": p} for p in names[:3]]},
                 {"attachments": [{"path": names[0]}]}]
    note = env.record({"findings": findings})[1]
    assert [len(r["files"]) for r in _records(env)] == [3, 3, 3, 3, 0]
    assert "over 3 files per finding" in note and "over 12 files per run" in note


@pytest.mark.parametrize("target", ["hold", "json"])
def test_a_write_error_when_holding_is_a_note(env, monkeypatch, target):
    real = ATT._write_atomic

    def fail(dest, data):
        if (dest.name == ATT.HELD_FILE) == (target == "json"):
            raise OSError(28, "No space left on device")
        real(dest, data)
    monkeypatch.setattr(ATT, "_write_atomic", fail)
    ATT.hold(env.run_dir, _sent({"a.png": PNG}))                       # does not raise
    note = env.record(_answer("a.png"))[1]
    assert _records(env)[0]["files"] == [] and not env.held.exists()
    if target == "json":
        assert note == ATT.NOT_HELD                                    # not "older version"
    else:
        assert "could not be held: No space left on device" in note


@pytest.mark.parametrize("target", ["_write_file", "_append"])
def test_the_held_folder_is_kept_when_storing_fails(env, monkeypatch, target):
    ATT.hold(env.run_dir, _sent({"a.png": PNG}))

    def fail(*a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(ATT, target, fail)
    note = env.record(_answer("a.png"))[1]
    assert f"the worker's pictures are kept in {env.held}" in note
    assert (env.held / _sha(PNG)).read_bytes() == PNG


def test_an_old_workers_frame(env):
    ATT.hold(env.run_dir, None)
    assert _doc(env) == {"sent": False, "paths": {}, "notes": []}
    assert env.record(_answer("a.png", "b.png", decision=["a.png"]))[1] == ATT.OLD_WORKER
    assert env.record(_answer(), "002-implementer")[1] is None


def test_recording_twice_uses_the_index(env):
    ATT.hold(env.run_dir, _sent({"a.png": PNG}))
    answer = _answer("a.png", decision=["a.png"])
    first = env.record(answer)
    again = env.record(answer)
    assert first == again and first[1] is None and len(_records(env)) == 2
    assert again[0][0]["files"][0]["sha256"] == _sha(PNG)


def test_reused_records_count_towards_the_run_limit(env):
    files = {f"{i}.png": _png(i) for i in range(12)}
    ATT.hold(env.run_dir, _sent(files))
    names = list(files)
    findings = [{"attachments": [{"path": p} for p in names[i:i + 3]]} for i in (0, 3, 6, 9)]
    env.record({"findings": findings})
    ATT.hold(env.run_dir, _sent(files))
    note = env.record({"findings": findings + [{"attachments": [{"path": "0.png"}]}]})[1]
    assert note == "0.png: over 12 files per run"


@pytest.mark.parametrize("result", ["no answer", "write-back failed"])
def test_an_unrecorded_answer_drops_the_held_bytes(tmp_path, result):
    w = _world(tmp_path)
    run_dir = S.runs_dir(w.cfg, CID) / RUN
    ATT.hold(run_dir, _sent({"a.png": PNG}))
    rr = R.RunResult(exit_code=1, timed_out=False, interrupted=False, duration_s=1.0,
                     is_error=True, cost_usd=0.0, worker="box",
                     writeback_failed=result == "write-back failed")
    _events(w, S.read_state(w.cfg, CID), rr)
    assert not (run_dir / ATT.HELD_DIR).exists() and (run_dir / ATT.HELD_FILE).is_file()
    assert _stored(w) == []


# ---- adoption, a local run, a re-read result ---------------------------------------------------

def _stopped_after_hold(tmp_path, monkeypatch):
    """A runner that held the `done` frame's pictures and stopped before the job record went."""
    class Stop(Exception):
        pass
    script = _write_script(tmp_path / "worker.json", _writer(_answer(".nw-attach/p.png")))
    w = _world(tmp_path)
    _remote(w, script)
    req = _req(w)
    _start(w, req)
    ctx = _ctx(w, _write_script(tmp_path / "local.json", []))
    real = R.write_run_record

    def stop(*a):
        raise Stop
    monkeypatch.setattr(R, "write_run_record", stop)
    st = S.read_state(w.cfg, CID)
    with pytest.raises(Stop):
        R.RemoteRunner(w.cfg, st, WK.load(w.cfg)[0]).run(req)
    monkeypatch.setattr(R, "write_run_record", real)
    job = RPS.job_id_for(CID, RUN)
    assert (req.run_dir / ATT.HELD_DIR / _sha(SHOT)).is_file()
    assert RJ.read(w.cfg, job)["writeback"] == "applied"
    return w, ctx, req, job


def _record_twice(w, result):
    st = S.read_state(w.cfg, CID)
    _local_copy(w)
    first = _events(w, st, result)
    again = _events(w, st, result)
    assert _stored(w) == [_sha(SHOT)] and len(_records(w)) == 1
    assert _records(w)[0]["files"][0]["sha256"] == _sha(SHOT)
    for events in (first, again):
        assert [p for e, p in events
                if e == "finding" and p["title"] == ATT.NOTE_TITLE] == []


@pytest.mark.parametrize("how", ["attach", "applied"])
def test_the_adopting_runner_stores_the_pictures(tmp_path, monkeypatch, how):
    w, ctx, req, job = _stopped_after_hold(tmp_path, monkeypatch)
    if how == "applied":                        # the worker no longer has the job
        (req.run_dir / "result.json").write_text(json.dumps(
            {"type": "result", "structured_output": _answer(".nw-attach/p.png"),
             "is_error": False, "total_cost_usd": 0.5}))
        monkeypatch.setattr(RPS, "_attach", lambda *a: ("lost", "unknown"))
    applied = []
    real = RPS._applied
    monkeypatch.setattr(RPS, "_applied", lambda *a: applied.append(1) or real(*a))
    res = _adopt(w, ctx, req)
    assert res.run_result.worker == "box" and res.run_result.verdict
    assert bool(applied) == (how == "applied")
    _record_twice(w, res.run_result)


def test_a_lost_job_run_locally_in_the_same_folder_ignores_held_files(tmp_path):
    w = _world(tmp_path)
    _remote(w, _write_script(tmp_path / "worker.json", []))
    req = _req(w)
    ATT.hold(req.run_dir, _sent({".nw-attach/p.png": JPG}))
    _local_copy(w)
    local = R.FakeRunner(_write_script(tmp_path / "local.json", [
        {"verdict": _answer(".nw-attach/p.png"), "cost_usd": 0.0}]))
    st = S.read_state(w.cfg, CID)
    rec = {"job_id": RPS.job_id_for(CID, RUN)}     # held, then the worker lost the job
    rr = R.RemoteRunner(w.cfg, st, WK.load(w.cfg)[0], local=local, record=rec, request=req)
    result = RPS._lost(rr, req, None, rec, "unknown")
    assert result.worker is None and result.verdict
    assert not (req.run_dir / ATT.HELD_FILE).exists()
    assert not (req.run_dir / ATT.HELD_DIR).exists()
    _events(w, st, result)
    assert _stored(w) == [_sha(LOCAL)]


def test_a_result_reread_with_collect_reads_no_local_file(tmp_path):
    w = _world(tmp_path)
    req = _req(w)
    req.run_dir.mkdir(parents=True)
    (req.run_dir / "result.json").write_text(json.dumps(
        {"type": "result", "structured_output": _answer(".nw-attach/p.png"),
         "is_error": False, "total_cost_usd": 0.5}))
    (req.run_dir / "exit.json").write_text(json.dumps({"exit_code": 0, "duration_s": 1.0}))
    ATT.hold(req.run_dir, _sent({".nw-attach/p.png": JPG}))
    _local_copy(w)
    result = R.collect(req, w.cfg)
    assert result.worker is None and result.verdict
    _events(w, S.read_state(w.cfg, CID), result)
    assert _stored(w) == [_sha(JPG)]
