"""SPEC-0993 end-to-end, offline: pictures outlive the worktree, a bad one never fails or parks,
and a campaign that attaches nothing leaves no trace."""
import os
import time
from pathlib import Path

import pytest

from nightwright.agentic import attachments as ATT
from nightwright.agentic import disk_clean as DC
from nightwright.agentic import queue as Q
from nightwright.agentic import spec_review as SR
from nightwright.agentic import store as S
from test_agentic_e2e import (_git, added, impl_done, make_cfg, make_repo, review, run_cli, script)
from test_agentic_queue import _apply, _rr, opened  # noqa: F401 - `opened` is a fixture
from test_agentic_spec_review_loop import begin, finding, reviewed, wtree
from test_agentic_spec_writer import spec_written, start

pytestmark = pytest.mark.integration

SHOT = r"printf '\211PNG\r\n\032\ndata' > .nw-attach/r1.png"


def _run(tmp_path, monkeypatch, runs):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, runs))
    cid = added(cfg, monkeypatch)
    r = run_cli(cfg, monkeypatch, ["queue", "run", "--until-idle", "--json-lines"])
    assert r.exit_code == 0, r.output
    return repo, cfg, cid, S.read_state(cfg, cid)


def test_pictures_are_kept_after_merge_and_sweep(tmp_path, monkeypatch):
    shot = {"attachments": [{"path": ".nw-attach/r1.png", "caption": "Before", "role": "before"}],
            "metadata": {"part": ["U3"]}}
    impl = impl_done(shell=[SHOT])
    impl["verdict"]["decisions"] = [{"title": "Kept the net", "reason": "shorter", **shot}]
    finding = {"severity": "nit", "title": "spacing", "suggested_fix": "none",
               "files": ["feature.txt"], **shot}
    bad = {"severity": "nit", "title": "bad one", "suggested_fix": "none",
           "attachments": [{"path": "/etc/hostname"}], "metadata": 5}
    repo, cfg, cid, st = _run(tmp_path, monkeypatch, [impl, review(findings=[finding, bad])])

    assert st["state"] == "MERGED" and st["counters"]["parks"] == 0, st
    assert not Path(st["repo"]["worktree"]).exists()
    if _git(repo, "branch", "--list", st["repo"]["branch"]).strip():
        _git(repo, "branch", "-D", st["repo"]["branch"])
    assert ".nw-attach" not in _git(repo, "log", "--name-only", "--format=")

    pdir = ATT.project_dir(cfg, st.get("project"))
    rows = ATT.read_index(pdir)
    records = [r for r in rows if r.get("owner")]
    assert [(r["owner"], r["title"]) for r in records] == [
        ("decision", "Kept the net"), ("finding", "spacing"), ("finding", "bad one")]
    assert [r["metadata"] for r in records] == [{"part": ["U3"]}, {"part": ["U3"]}, {}]
    sha = records[0]["files"][0]["sha256"]
    assert records[1]["files"][0]["sha256"] == sha and records[2]["files"] == []
    stored = pdir / f"{sha}.png"
    assert stored.read_bytes() == b"\x89PNG\r\n\x1a\ndata"
    assert records[0]["campaign"] == cid and records[0]["head"] and records[0]["spec"] == "SPEC-0001"

    commits = [(r["run_id"], r["commit"]) for r in rows if "commit" in r]
    assert [c[0] for c in commits] == [records[0]["run_id"]]
    assert commits[0][1] == next(e["sha"] for e in S.read_ledger(cfg, cid, types=["commit"]))
    assert [r["merged"] for r in rows if "merged" in r] == [st["close"]["merged_sha"]]

    (decided,) = S.read_ledger(cfg, cid, types=["agent_decisions"])
    assert decided["decisions"][0]["files"][0]["sha256"] == sha
    notes = [f for f in S.read_ledger(cfg, cid, types=["finding"])
             if f["title"] == "attachment refused"]
    assert len(notes) == 1 and "absolute path" in notes[0]["detail"]
    assert "`metadata` is not an object" in notes[0]["detail"]
    ok = {e["persona"]: e["verdict_ok"] for e in S.read_ledger(cfg, cid, types=["run.end"])}
    assert ok["implementer"] and ok["conformance_reviewer"], ok    # the bad `metadata` included
    assert "attachments" not in st["last_review"]["verdicts"]["conformance_reviewer"]["findings"][0]

    old = time.time() - 400 * 86400
    for p in [*pdir.iterdir(), pdir]:
        os.utime(p, (old, old))
    before = sorted(p.name for p in pdir.iterdir())
    assert DC.sweep(cfg, force=True)["ran"] is True
    assert sorted(p.name for p in pdir.iterdir()) == before


def test_a_fix_loop_names_the_stored_file_of_the_reviewers_picture(tmp_path, monkeypatch):
    """SPEC-1001: the implementer's second prompt names the stored file, not the answer's path."""
    fix = review("fix")
    fix["shell"] = ["mkdir -p .nw-attach && echo '*' > .nw-attach/.gitignore && " + SHOT]
    fix["verdict"]["findings"][0].update(
        about=["SECRET-about"], metadata={"net": ["SECRET-meta"]},
        attachments=[{"path": ".nw-attach/r1.png", "caption": "Broken net", "role": "evidence"}])
    _repo, cfg, cid, st = _run(tmp_path, monkeypatch,
                               [impl_done(), fix, impl_done(content="hello again\n"), review()])
    assert st["state"] == "MERGED" and st["counters"]["parks"] == 0, st

    (rec,) = [r for r in ATT.read_index(ATT.project_dir(cfg, st.get("project"))) if r.get("owner")]
    stored = ATT.project_dir(cfg, st.get("project")) / f"{rec['files'][0]['sha256']}.png"
    assert stored.is_file()
    runs = S.campaign_dir(cfg, cid) / "runs"
    prompt = sorted(runs.glob("*-implementer/prompt.md"))[1].read_text()
    assert f'  picture (evidence) "Broken net": {stored.absolute()}' in prompt
    assert not [w for w in ("SECRET-about", "SECRET-meta", ".nw-attach/r1.png") if w in prompt]


def test_a_fix_loop_carries_no_keys_and_a_symlinked_folder_is_noted(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    first = impl_done(shell=[f"rm -rf .nw-attach && ln -s {outside} .nw-attach"])
    first["verdict"]["decisions"] = [{"title": "SECRET-decision", "reason": "r"}]
    fix = review("fix")
    fix["verdict"]["findings"][0].update(
        about=["SECRET-about"], attachments=[{"path": "SECRET.png", "caption": "SECRET-caption"}])
    second = impl_done(content="hello again\n")
    _repo, cfg, cid, st = _run(tmp_path, monkeypatch, [first, fix, second, review()])
    assert st["state"] == "MERGED" and st["counters"]["parks"] == 0, st

    runs = S.campaign_dir(cfg, cid) / "runs"
    later = [p.read_text() for p in sorted(runs.glob("*/prompt.md"))[2:]]
    assert len(later) == 2 and "feature.txt is wrong" in later[0]     # the fix brief arrived
    for prompt in later:
        assert not [w for w in ("SECRET-about", "SECRET-caption", "SECRET.png", "SECRET-decision")
                    if w in prompt]
    assert list(outside.iterdir()) == []
    notes = [f["detail"] for f in S.read_ledger(cfg, cid, types=["finding"])
             if f["title"] == "attachment refused"]
    assert any("`.nw-attach` is not a real directory" in n for n in notes), notes


def test_nothing_attached_leaves_no_trace(tmp_path, monkeypatch):
    _repo, cfg, cid, st = _run(tmp_path, monkeypatch, [impl_done(), review()])
    assert st["state"] == "MERGED", st
    assert S.read_ledger(cfg, cid, types=["agent_decisions"]) == []
    assert not [f for f in S.read_ledger(cfg, cid, types=["finding"])
                if f["title"] == "attachment refused"]
    assert not ATT.store_root(cfg).exists()


def test_a_campaign_spec_reviewers_picture_is_kept_and_left_out_of_the_review(tmp_path,
                                                                            monkeypatch):
    shot = "mkdir -p .nw-attach && echo '*' > .nw-attach/.gitignore && " + SHOT
    nit = {**finding("nit", "draw the net"), "metadata": {"part": ["U3"]},
           "attachments": [{"path": ".nw-attach/r1.png", "caption": "Plan", "role": "proposed"}]}
    cfg, _repo, _iid, cid = begin(tmp_path, monkeypatch, [reviewed(findings=[nit], shell=[shot])])
    Q.tick(cfg)                                     # the review: approve and accept
    st = S.read_state(cfg, cid)
    assert st["state"] == "IMPLEMENTING", st.get("park")

    pdir = ATT.project_dir(cfg, st.get("project"))
    (rec,) = [r for r in ATT.read_index(pdir) if r.get("owner")]
    assert (rec["persona"], rec["run_id"]) == ("spec_reviewer", "002-spec_reviewer")
    assert (rec["owner"], rec["title"], rec["metadata"]) == ("finding", "draw the net",
                                                               {"part": ["U3"]})
    (file,) = rec["files"]
    assert (file["caption"], file["role"]) == ("Plan", "proposed")
    assert (pdir / f"{file['sha256']}.png").read_bytes() == b"\x89PNG\r\n\x1a\ndata"

    doc = SR.load_review(cfg, "SPEC-0002", st["spec_review"]["sha"])
    (saved,) = doc["findings"]
    assert saved["title"] == "draw the net" and not {"attachments", "metadata"} & set(saved)
    assert ".nw-attach" not in _git(wtree(cfg, cid), "log", "--name-only", "--format=")


def test_a_recovered_run_of_an_unregistered_persona_keeps_its_picture(opened):    # noqa: F811
    cfg, cid, ctx = opened
    st = S.read_state(cfg, cid)
    (Path(st["repo"]["worktree"]) / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\nkept")
    verdict = {"decisions": [{"title": "D", "reason": "r",
                              "attachments": [{"path": "shot.png"}]}]}
    _apply(ctx, cfg, cid, "unknown", persona="resolver", run_id="009-resolver",
           run_result=_rr(verdict), budget=1.0)
    pdir = ATT.project_dir(cfg, st.get("project"))
    (rec,) = [r for r in ATT.read_index(pdir) if r.get("owner")]
    assert (rec["persona"], rec["run_id"], rec["title"]) == ("resolver", "009-resolver", "D")
    assert (pdir / f"{rec['files'][0]['sha256']}.png").read_bytes().endswith(b"kept")
    (ev,) = S.read_ledger(cfg, cid, types=["agent_decisions"])
    assert ev["decisions"][0]["files"][0]["sha256"] == rec["files"][0]["sha256"]


@pytest.mark.parametrize("rejected", [False, True])
def test_a_spec_writers_planned_layout_picture_is_kept_and_not_committed(tmp_path, monkeypatch,
                                                                         rejected):
    """SPEC-1003: also when the write is rejected; the folder is there before the run."""
    decision = {"title": "Planned page", "reason": "the list moves up",
                "attachments": [{"path": ".nw-attach/r1.png", "role": "proposed"}]}
    extra = {"stray.txt": "not the spec\n"} if rejected else None     # fails the changed-files check
    cfg, _repo, _iid, cid = start(tmp_path, monkeypatch, lambda i: [
        {**spec_written(2, i, extra_files=extra, verdict={"decisions": [decision]}),
         "shell": ["test -f .nw-attach/.gitignore && " + SHOT]}])
    Q.tick(cfg)
    st = S.read_state(cfg, cid)
    writes = S.read_ledger(cfg, cid, types=["agent_decisions"])
    assert [d["title"] for d in writes[0]["decisions"]] == ["Planned page"]
    pdir = ATT.project_dir(cfg, st.get("project"))
    (rec,) = [r for r in ATT.read_index(pdir) if r.get("owner")]
    assert (rec["persona"], rec["owner"]) == ("spec_writer", "decision")
    (file,) = rec["files"]
    assert file["role"] == "proposed"
    assert (pdir / f"{file['sha256']}.png").read_bytes() == b"\x89PNG\r\n\x1a\ndata"
    committed = _git(wtree(cfg, cid), "log", "--name-only", "--format=")
    assert ".nw-attach" not in committed
    assert (st["state"] == "SPEC_REVIEW") is not rejected, st
    assert ("add-a-thing.md" in committed) is not rejected
