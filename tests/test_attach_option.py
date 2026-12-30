"""SPEC-1002: `--attach` on `nw queue escalate`, `nw idea` and `nw idea log`."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright import explore as EX
from nightwright.agentic import attachments as ATT
from nightwright.agentic import escalations as ESC
from nightwright.agentic import mailbox as M
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import ideas_build as IDEAS
from nightwright.agentic.dashboard import inbox as INBOX
from nightwright.cli import cli
from test_agentic_escalations import CID, _camp, calls  # noqa: F401 - autouse
from test_dashboard_ideas_integration import _cfg as _ideas_cfg

pytestmark = pytest.mark.fast

PNG = b"\x89PNG\r\n\x1a\nshot"
JPG = b"\xff\xd8\xffdrawing"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(*args):
    return CliRunner().invoke(cli, [str(a) for a in args])


def ok(*args):
    r = run(*args)
    assert r.exit_code == 0, r.output
    return r.output


def prepare(tmp_path, monkeypatch):
    for key in ("NW_MAILBOX_ADDR", "NW_CAMPAIGN", "CLAUDE_CODE_SESSION_ID", "CLAUDECODE"):
        monkeypatch.delenv(key, raising=False)
    tmp_path.mkdir(exist_ok=True)
    cfg = _ideas_cfg(tmp_path)
    cfg["agentic"] = {"lease_ttl_s": 120}
    cfg["outbox_targets"]["Meta-Tools"] = {"repo_path": str(tmp_path)}
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    (tmp_path / "shot.png").write_bytes(PNG)
    (tmp_path / "draw.jpg").write_bytes(JPG)
    monkeypatch.chdir(tmp_path)
    return cfg


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    return prepare(tmp_path, monkeypatch)


def parked(cfg):
    return _camp(cfg, "PARKED", idea={"id": "IDEA-002"}, park={
        "reason": "loop_exhausted", "detail": "d", "since": S.now_iso(),
        "resume_to": "IMPLEMENTING"})


def index(cfg):
    return [row for pdir in ATT.store_root(cfg).glob("*") for row in ATT.read_index(pdir)]


def ideas_text(cfg):
    return Path(cfg["org_ideas_file"]).read_text(encoding="utf-8")


def ask(*extra):
    return ["queue", "escalate", *extra, "--question", "which one?"]


# ---- nw queue escalate --attach ---------------------------------------------------------------

def test_the_dry_run_names_the_pictures_and_writes_nothing(cfg):
    parked(cfg)
    doc = json.loads(ok(*ask(CID), "--attach", "shot.png", "--json"))
    assert doc["attachments"] == [{"source_path": "shot.png", "sha256": sha(PNG),
                                   "role": "evidence", "caption": "shot.png"}]
    stored = ATT.project_dir(cfg, "Meta-Tools") / f"{sha(PNG)}.png"
    assert doc["facts"][-1] == f'picture "shot.png": {stored}'
    assert "shot.png" in ok(*ask(CID), "--attach", "shot.png")
    assert not ATT.store_root(cfg).exists() and ESC.list_all(cfg) == []
    assert S.read_state(cfg, CID)["park"]["reason"] == "loop_exhausted"


@pytest.mark.parametrize("mode", ["campaign", "defer", "no campaign"])
def test_a_question_keeps_its_pictures(cfg, mode):
    args = []
    if mode != "no campaign":
        parked(cfg)
        args = [CID] + (["--defer"] if mode == "defer" else [])
    else:
        args = ["--idea", "IDEA-002"]
    doc = json.loads(ok(*ask(*args), "--fact", "gate green", "--attach", "shot.png",
                        "--attach", cfg["specs_dir"] + "/../draw.jpg", "--yes", "--json"))
    rec = ESC.read(cfg, "ESC-0001")
    pdir = ATT.project_dir(cfg, rec["project"])
    assert (pdir / f"{sha(PNG)}.png").read_bytes() == PNG
    assert (pdir / f"{sha(JPG)}.jpg").read_bytes() == JPG
    assert rec["attachments"] == [{"sha256": sha(PNG), "role": "evidence", "caption": "shot.png"},
                                  {"sha256": sha(JPG), "role": "evidence", "caption": "draw.jpg"}]
    assert rec["facts"][-2:] == [f'picture "shot.png": {pdir / (sha(PNG) + ".png")}',
                                 f'picture "draw.jpg": {pdir / (sha(JPG) + ".jpg")}']
    assert doc["escalation"]["attachments"] == rec["attachments"]
    (mail,) = M.read_inbox(cfg, "human")
    assert "\npictures: 2 (nw escalations show ESC-0001)\n" in mail["text"]
    assert 'picture "shot.png"' in ok("escalations", "show", "ESC-0001")
    (row,) = index(cfg)
    assert (row["owner"], row["source"], row["index"], row["title"]) == \
        ("attached", "ESC-0001", 0, "which one?")
    assert (row["project"], row["campaign"], row["idea"], row["spec"]) == \
        (rec["project"], rec["campaign"], rec["idea_id"], rec["spec_id"])
    assert rec["idea_id"] == "IDEA-002"
    assert (row["run_id"], row["persona"], row["head"], row["metadata"]) == (None, None, None, {})
    assert row["files"][0] == {"sha256": sha(PNG), "type": "image/png", "bytes": len(PNG),
                               "caption": "shot.png", "role": "evidence", "name": "shot.png"}


def test_without_attach_a_question_is_as_before(cfg):
    parked(cfg)
    doc = json.loads(ok(*ask(CID), "--yes", "--json"))
    assert "attachments" not in doc and "attachments" not in doc["escalation"]
    assert not any(f.startswith("picture ") for f in doc["escalation"]["facts"])
    (mail,) = M.read_inbox(cfg, "human")
    assert "pictures:" not in mail["text"]
    assert not ATT.store_root(cfg).exists()
    (entry,) = INBOX.build_inbox(cfg, [])["escalations"]
    assert "pictures" not in entry


@pytest.mark.parametrize("campaign", [True, False])
def test_a_joined_question_gets_only_the_pictures_it_does_not_hold(cfg, campaign):
    if campaign:
        parked(cfg)
    args = [CID] if campaign else []
    ok(*ask(*args), "--attach", "shot.png", "--yes")
    out = ok(*ask(*args), "--attach", "shot.png", "--attach", "draw.jpg", "--yes")
    assert "ESC-0001 already asks this" in out
    ok(*ask(*args), "--attach", "draw.jpg", "--yes")
    (rec,) = ESC.list_all(cfg)
    assert [a["sha256"] for a in rec["attachments"]] == [sha(PNG), sha(JPG)]
    assert [f.split('"')[1] for f in rec["facts"] if f.startswith("picture ")] == \
        ["shot.png", "draw.jpg"]
    assert [f["sha256"] for r in index(cfg) for f in r["files"]] == [sha(PNG), sha(JPG)]
    assert len(M.read_inbox(cfg, "human")) == 1


def test_a_file_changed_since_the_plan_is_refused(cfg):
    plan = ESC.plan_escalate(cfg, None, question="which?", attach=["shot.png"])
    Path("shot.png").write_bytes(JPG)
    with pytest.raises(ValueError, match="changed since the plan"):
        ESC.apply_escalate(cfg, plan)
    assert ESC.list_all(cfg) == [] and not ATT.store_root(cfg).exists()


def _fail(*_a, **_kw):
    raise OSError("disk full")


def test_a_store_error_leaves_no_record_and_no_park(cfg, monkeypatch):
    parked(cfg)
    monkeypatch.setattr(ATT, "_write_file", _fail)
    r = run(*ask(CID), "--attach", "shot.png", "--yes")
    assert r.exit_code != 0 and "disk full" in r.output
    assert ESC.list_all(cfg) == [] and M.read_inbox(cfg, "human") == []
    assert S.read_state(cfg, CID)["park"]["reason"] == "loop_exhausted"


def test_an_index_error_keeps_the_question_and_is_reported(cfg, monkeypatch):
    monkeypatch.setattr(ATT, "_append", _fail)
    r = run(*ask(), "--attach", "shot.png", "--yes")
    assert r.exit_code == 0, r.output
    assert "ESC-0001: the pictures were not added to the index: disk full" in r.stderr
    assert ESC.read(cfg, "ESC-0001")["attachments"]


# ---- nw idea --attach -------------------------------------------------------------------------

def _no_stamps(text):
    return re.sub(r"[\[<]\d{4}-\d\d-\d\d[^\]>]*[\]>]|\d{4}-\d\d-\d\dT[\d:+-]+", "TS", text)


def test_capture_and_log_leave_the_idea_as_without_attach(tmp_path, monkeypatch):
    texts = []
    for name, extra in (("plain", []), ("attached", ["--attach", "shot.png"])):
        cfg = prepare(tmp_path / name, monkeypatch)
        ok("idea", *extra, "A", "new", "one")
        ok("idea", "Another", "one", *extra)
        ok("idea", "log", "A new one", "--note", "seen", *extra)
        texts.append(_no_stamps(ideas_text(cfg)))
    assert texts[0] == texts[1]
    rows = index(cfg)
    assert [r["title"] for r in rows] == ["A new one", "Another one"]    # the log repeats a file
    assert all(r["owner"] == "attached" and r["source"] == r["idea"]
               and r["idea"].startswith("IDEA-") and r["campaign"] is None for r in rows)


def test_a_leading_attach_still_reaches_a_subcommand(cfg):
    before = ideas_text(cfg)
    ok("idea", "--attach", "shot.png", "log", "IDEA-002", "--note", "to the log")
    assert "to the log" in ideas_text(cfg) and len(ideas_text(cfg)) > len(before)
    assert [r["source"] for r in index(cfg)] == ["IDEA-002"]


def test_capture_and_log_print_and_record_project_and_spec(cfg):
    out = ok("idea", "--attach=shot.png", "Some", "text", "--project", "Meta-Tools")
    stored = ATT.project_dir(cfg, "Meta-Tools") / f"{sha(PNG)}.png"
    assert f"picture shot.png: {stored}" in out and stored.read_bytes() == PNG
    (row,) = index(cfg)
    assert (row["project"], row["spec"], row["title"]) == ("Meta-Tools", None, "Some text")
    out = ok("idea", "log", "IDEA-002", "--note", "n", "--attach", "draw.jpg")
    assert "picture draw.jpg: " in out
    (row,) = [r for r in index(cfg) if r["source"] == "IDEA-002"]
    assert (row["project"], row["spec"]) == ("Meta-Tools", "SPEC-0002")


def test_show_lists_the_pictures_of_commands_and_questions(cfg):
    before_text = ok("idea", "show", "IDEA-002", "--plain")
    before = json.loads(ok("idea", "show", "IDEA-002", "--json"))
    assert "pictures" not in before and "pictures:" not in before_text
    ok("idea", "log", "IDEA-002", "--note", "n", "--attach", "shot.png")
    ok(*ask("--idea", "IDEA-002"), "--attach", "shot.png", "--attach", "draw.jpg", "--yes")
    pics = json.loads(ok("idea", "show", "IDEA-002", "--json"))["pictures"]
    assert [p["name"] for p in pics] == ["shot.png", "draw.jpg"]
    assert all(Path(p["path"]).is_file() for p in pics)
    out = ok("idea", "show", "IDEA-002", "--plain")
    assert all(f"    {p['name']}: {p['path']}\n" in out for p in pics)
    assert "pictures" not in json.loads(ok("idea", "show", "IDEA-003", "--json"))


def test_show_leaves_out_a_store_that_cannot_be_read(cfg, monkeypatch):
    ok("idea", "log", "IDEA-002", "--note", "n", "--attach", "shot.png")
    monkeypatch.setattr(ATT, "listing", _fail)
    assert "pictures" not in json.loads(ok("idea", "show", "IDEA-002", "--json"))


def test_a_store_error_after_the_write_says_what_was_written(cfg, monkeypatch):
    monkeypatch.setattr(ATT, "_write_file", _fail)
    r = run("idea", "Some", "text", "--attach", "shot.png")
    assert r.exit_code != 0 and "Some text" in ideas_text(cfg)
    assert re.search(r"captured IDEA-\d+, but the pictures were not stored: disk full", r.output)
    r = run("idea", "log", "IDEA-002", "--note", "kept note", "--attach", "shot.png")
    assert r.exit_code != 0 and "kept note" in ideas_text(cfg)
    assert "the note was written, but the pictures were not stored: disk full" in r.output


def test_a_failed_summary_still_stores_the_pictures(cfg, monkeypatch):
    monkeypatch.setattr(EX, "set_summary", _fail)
    r = run("idea", "Some", "text", "--summary", "s", "--attach", "shot.png")
    assert r.exit_code != 0 and "but the Summary was not written" in r.output
    (row,) = index(cfg)
    assert row["files"][0]["sha256"] == sha(PNG)
    monkeypatch.setattr(ATT, "_write_file", _fail)
    r = run("idea", "More", "text", "--summary", "s", "--attach", "draw.jpg")
    assert r.exit_code != 0 and "but the Summary was not written" in r.output
    assert "but the pictures were not stored" in r.output


# ---- refusals ---------------------------------------------------------------------------------

def _bad(tmp_path, kind):
    """`(the --attach values, the path the message names, the reason)`."""
    bad = tmp_path / "bad.png"
    if kind == "symlink":
        bad.symlink_to(tmp_path / "shot.png")
    elif kind == "fifo":
        os.mkfifo(bad)
    elif kind == "folder":
        bad.mkdir()
    elif kind == "text":
        bad.write_text("hello")
    elif kind == "large":
        bad.write_bytes(PNG + b"0" * ATT.MAX_FILE_BYTES)
    elif kind == "fourth":
        return ["shot.png", "draw.jpg", "shot.png", "fourth.png"], "fourth.png", "over 3 files"
    reason = {"missing": "cannot be opened", "symlink": "is a symlink",
              "fifo": "not a regular file", "folder": "not a regular file",
              "text": "not a PNG or JPEG", "large": "over 2 MiB"}[kind]
    return ["shot.png", "bad.png"], "bad.png", reason


@pytest.mark.parametrize("kind", ["missing", "symlink", "fifo", "folder", "text", "large",
                                  "fourth"])
def test_a_refused_file_writes_nothing(cfg, tmp_path, kind):
    parked(cfg)
    before = ideas_text(cfg)
    values, named, reason = _bad(tmp_path, kind)
    attach = [a for v in values for a in ("--attach", v)]
    for args in ([*ask(CID), "--yes"], ask(CID), ["idea", "Some", "text"],
                 ["idea", "log", "IDEA-002", "--note", "n"]):
        r = run(*args, *attach)
        assert r.exit_code != 0 and f"{named}: {reason}" in r.output, r.output
    assert ideas_text(cfg) == before and ESC.list_all(cfg) == []
    assert M.read_inbox(cfg, "human") == [] and not ATT.store_root(cfg).exists()
    assert S.read_state(cfg, CID)["park"]["reason"] == "loop_exhausted"


def test_a_symlinked_parent_folder_and_a_file_at_the_limit_are_taken(tmp_path, cfg):
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "big.png").write_bytes(PNG.ljust(ATT.MAX_FILE_BYTES, b"0"))
    (tmp_path / "link").symlink_to(tmp_path / "real")
    (entry,) = ATT.read_all(["link/big.png"])
    assert len(entry["data"]) == ATT.MAX_FILE_BYTES
    assert len(ATT.read_all(["shot.png", "shot.png", "draw.jpg"])) == 2      # one per checksum


# ---- the index --------------------------------------------------------------------------------

def test_attached_records_are_listed_and_grouped_apart(cfg):
    parked(cfg)
    ok(*ask(CID), "--attach", "shot.png", "--yes")
    (rec,) = json.loads(ok("attachments", "list", "--campaign", CID))["records"]
    assert rec["owner"] == "attached" and Path(rec["files"][0]["path"]).is_file()
    found = ATT.for_campaign(cfg, S.read_state(cfg, CID))
    assert found == {"findings": [], "decisions": [], "attached": [
        {"source": "ESC-0001", "title": "which one?", "metadata": {},
         "files": [{"sha256": sha(PNG), "caption": "shot.png", "role": "evidence"}]}]}
    decision = {"owner": "decision", "title": "t", "reason": "r", "metadata": {}, "files": []}
    assert "attached" not in ATT.grouped([decision])


def test_attached_bytes_do_not_count_against_a_campaigns_runs(cfg, tmp_path, monkeypatch):
    parked(cfg)
    ok(*ask(CID), "--attach", "shot.png", "--yes")
    (tmp_path / "run.jpg").write_bytes(JPG)
    monkeypatch.setattr(ATT, "MAX_CAMPAIGN_BYTES", len(JPG))
    state = {**S.read_state(cfg, CID), "repo": {"worktree": str(tmp_path)}}
    answer = {"decisions": [{"title": "d", "attachments": [{"path": "run.jpg"}]}]}
    decisions, note = ATT.record(cfg, state, "implementer", "001", answer)
    assert note is None and decisions[0]["files"][0]["sha256"] == sha(JPG)


# ---- the data side of the pages ---------------------------------------------------------------

def test_the_inbox_entry_carries_the_pictures(cfg):
    ok(*ask(), "--attach", "shot.png", "--yes")
    (entry,) = INBOX.build_inbox(cfg, [])["escalations"]
    assert entry["pictures"] == [{"sha256": sha(PNG), "role": "evidence", "caption": "shot.png"}]


def test_the_idea_page_has_the_pictures_after_the_project_changed(cfg):
    ok("idea", "log", "IDEA-002", "--note", "n", "--attach", "shot.png")
    ok(*ask("--idea", "IDEA-002"), "--attach", "draw.jpg", "--yes")
    path = Path(cfg["org_ideas_file"])
    text = path.read_text(encoding="utf-8")
    head = text.index("IDEA-002")
    path.write_text(text[:head] + text[head:].replace(":PROJECT: Meta-Tools", ":PROJECT: jerome",
                                                      1), encoding="utf-8")
    detail = IDEAS.build(cfg)["details"]["IDEA-002"]
    assert detail["project"] == "jerome"
    assert [(a["source"], a["files"][0]["sha256"]) for a in detail["attachments"]["attached"]] == \
        [("IDEA-002", sha(PNG)), ("ESC-0001", sha(JPG))]


def test_a_read_error_is_refused_and_a_long_question_is_cut_as_the_title(cfg, monkeypatch):
    ok("queue", "escalate", "--question", "q" * 300, "--attach", "shot.png", "--yes")
    assert index(cfg)[0]["title"] == "q" * 200
    monkeypatch.setattr(ATT, "_read_capped", _fail)
    r = run("idea", "Some", "text", "--attach", "shot.png")
    assert r.exit_code != 0 and "shot.png: cannot be read: disk full" in r.output
    assert "Some text" not in ideas_text(cfg)


def test_a_printed_picture_line_keeps_brackets_and_is_not_wrapped(cfg, tmp_path):
    name = "[red]" + "x" * 150 + "\n[b].png"
    (tmp_path / name).write_bytes(PNG)
    shown = name.replace("\n", " ")                                  # control characters go
    stored = ATT.project_dir(cfg, None) / f"{sha(PNG)}.png"
    out = ok("idea", "Some", "text", "--attach", name)
    assert f"picture {shown}: {stored}\n" in out


def test_concurrent_stores_of_one_file_add_one_record(cfg):
    files = ATT.read_all(["shot.png"])
    start = threading.Barrier(8)

    def store():
        start.wait()
        ATT.store_attached(cfg, project=None, files=files, source="IDEA-002", title="t")

    threads = [threading.Thread(target=store) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r["source"] for r in index(cfg)] == ["IDEA-002"]
