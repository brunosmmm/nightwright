"""SPEC-0994: the readers of the attachment store and `nw attachments list`."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import click
import pytest
from click.testing import CliRunner

from nightwright.agentic import attachments as ATT
from nightwright.agentic import schemas as SC
from nightwright.agentic import store as S
from nightwright.agentic.cli_attachments import attachments_group
from nightwright.cli import cli
from nightwright.console import console

pytestmark = pytest.mark.fast

PNG = b"\x89PNG\r\n\x1a\nbody"
JPG = b"\xff\xd8\xffbody"
SHA_PNG = hashlib.sha256(PNG).hexdigest()
SHA_JPG = hashlib.sha256(JPG).hexdigest()


@pytest.fixture()
def env(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "a.png").write_bytes(PNG)
    (wt / "b.jpg").write_bytes(JPG)
    return SimpleNamespace(cfg={"data_dir": str(tmp_path / "data")}, wt=wt, tmp=tmp_path)


def _state(env, cid="C-1", project="Proj", spec="SPEC-0001"):
    return {"id": cid, "project": project, "spec_id": spec, "repo": {"worktree": str(env.wt)}}


def _record(env, answer, run_id="001", *, state=None, head=None, idea=None):
    _d, note = ATT.record(env.cfg, state or _state(env), "conformance_reviewer", run_id, answer,
                          head=head, idea=idea)
    assert note is None, note


def _finding(title="Wrong net", severity="major", metadata=None, files=()):
    out = {"severity": severity, "title": title, "files": ["a.py"],
           "attachments": [{"path": p, "caption": c, "role": r} for p, c, r in files]}
    if metadata is not None:
        out["metadata"] = metadata
    return out


def _snapshot(env):
    """Every name under the data folder, with a file's content."""
    return {str(p.relative_to(env.tmp)): p.read_bytes() if p.is_file() else None
            for p in (env.tmp / "data").rglob("*")}


def _cli(env, *args):
    return CliRunner().invoke(attachments_group, ["list", *args], obj=env.cfg)


def _titles(env, *args):
    result = _cli(env, *args)
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["schema"] == "nw.attachment.list.v1"
    return [r["title"] for r in doc["records"]]


# ---- for_campaign -----------------------------------------------------------------------------

def test_for_campaign_joins_and_lists_each_file_and_value_once(env):
    _record(env, {"findings": [_finding(severity="nit", metadata={"part": ["U3", "U3"]},
                                        files=[("a.png", "Before", "before")])],
                  "decisions": [{"title": "D", "reason": "why", "metadata": {"net": ["VBUS"]},
                                 "attachments": [{"path": "a.png", "caption": "first"}]}]})
    _record(env, {"findings": [_finding(metadata={"part": ["U4", "U3"], "net": ["GND"]},
                                        files=[("a.png", "Later", "proposed"),
                                               ("b.jpg", "New", "evidence")])],
                  "decisions": [{"title": "D", "reason": "why", "metadata": {"net": ["GND"]},
                                 "attachments": [{"path": "a.png", "caption": "second"}]},
                                {"title": "D", "reason": "another"}]}, "002")
    got = ATT.for_campaign(env.cfg, _state(env))
    (finding,) = got["findings"]
    assert finding["key"] and (finding["title"], finding["severity"]) == ("Wrong net", "major")
    assert finding["metadata"] == {"part": ["U3", "U4"], "net": ["GND"]}
    assert finding["files"] == [{"sha256": SHA_PNG, "caption": "Before", "role": "before"},
                                {"sha256": SHA_JPG, "caption": "New", "role": "evidence"}]
    joined, other = got["decisions"]
    assert joined == {"title": "D", "reason": "why", "metadata": {"net": ["VBUS", "GND"]},
                      "files": [{"sha256": SHA_PNG, "caption": "first", "role": "evidence"}]}
    assert other == {"title": "D", "reason": "another", "metadata": {}, "files": []}


def test_the_entry_takes_title_and_severity_from_its_newest_record(env):
    _record(env, {"findings": [_finding("wrong net", "nit", {"a": ["1"]})]})
    _record(env, {"findings": [_finding("Wrong  net", "major", {"a": ["1"]})]}, "002")
    (finding,) = ATT.for_campaign(env.cfg, _state(env))["findings"]
    assert (finding["title"], finding["severity"]) == ("Wrong  net", "major")


def test_for_campaign_returns_only_its_campaigns_records(env):
    _record(env, {"findings": [_finding(metadata={"a": ["1"]})]})
    _record(env, {"decisions": [{"title": "Theirs"}]}, state=_state(env, "C-2"))
    got = ATT.for_campaign(env.cfg, _state(env))
    assert got["decisions"] == [] and len(got["findings"]) == 1


def test_for_campaign_is_none_without_an_entry(env):
    assert ATT.for_campaign(env.cfg, _state(env)) is None            # no store
    assert not (env.tmp / "data").exists()
    _record(env, {"decisions": [{"title": "Theirs"}]}, state=_state(env, "C-2"))
    assert ATT.for_campaign(env.cfg, _state(env)) is None            # none of this campaign
    pdir = ATT.project_dir(env.cfg, "Proj")
    with (pdir / "index.jsonl").open("a") as f:                      # no file, no metadata
        f.write(json.dumps({"campaign": "C-1", "owner": "finding", "key": "k", "title": "t",
                            "files": []}) + "\n")
    assert ATT.for_campaign(env.cfg, _state(env)) is None


def test_an_old_about_list_is_the_key_about_and_the_index_is_not_rewritten(env):
    pdir = ATT.project_dir(env.cfg, "Proj")
    pdir.mkdir(parents=True)
    base = {"schema": "nw.attachment.record.v1", "project": "Proj", "campaign": "C-1",
            "owner": "finding", "files": []}
    index = pdir / "index.jsonl"
    index.write_text("".join(json.dumps(r) + "\n" for r in [
        {**base, "ts": "1", "key": "k", "title": "old", "about": ["U3", "U4"]},
        {**base, "ts": "2", "key": "e", "title": "empty", "about": []}]))
    before = index.read_bytes()
    (entry,) = ATT.for_campaign(env.cfg, _state(env))["findings"]
    assert entry["metadata"] == {"about": ["U3", "U4"]} and "about" not in entry
    old, empty = ATT.listing(env.cfg)
    assert (old["metadata"], empty["metadata"]) == ({"about": ["U3", "U4"]}, {})
    assert "about" not in old and "about" not in empty
    assert _titles(env, "--meta", "about=U4") == ["old"]
    assert index.read_bytes() == before


# ---- listing and the command ------------------------------------------------------------------

HEAD, RUN_COMMIT, MERGE = "a1" * 20, "b2" * 20, "c3" * 20
LATER_HEAD, LATER_COMMIT = "e5" * 20, "f6" * 20


@pytest.fixture()
def store(env, monkeypatch):
    """Two projects: `one` (with a head, a run commit and a merge) and `two`, and `later`,
    another run of `one`'s campaign with its own run commit."""
    stamps = iter(range(10, 99))
    monkeypatch.setattr(S, "now_iso", lambda: f"2026-01-01T00:00:{next(stamps)}Z")
    _record(env, {"findings": [_finding("one", metadata={"net": ["VBUS", "GND"], "k": ["a=b"]},
                                        files=[("a.png", "", "evidence")])]},
            head=HEAD, idea="IDEA-7")
    ATT.link(env.cfg, _state(env), run_id="001", commit=RUN_COMMIT)
    ATT.link(env.cfg, _state(env), merged=MERGE)
    _record(env, {"findings": [_finding("two", metadata={"net": ["VBUS"]})]}, "002",
            state=_state(env, "C-2", "Other", "SPEC-0002"), head="d4" * 20, idea="IDEA-8")
    _record(env, {"findings": [_finding("later", metadata={"net": ["SDA"]})]}, "003",
            head=LATER_HEAD)
    ATT.link(env.cfg, _state(env), run_id="003", commit=LATER_COMMIT)
    return env


def test_the_list_has_commits_merged_and_paths(store):
    result = _cli(store)
    assert result.exit_code == 0, result.output
    one, two, later = json.loads(result.output)["records"]
    assert (one["commits"], one["merged"]) == ([RUN_COMMIT], [MERGE])
    assert (later["commits"], later["merged"]) == ([LATER_COMMIT], [MERGE])
    assert (two["commits"], two["merged"], two["files"]) == ([], [], [])
    path = store.tmp / "data" / "attachments" / "Proj" / f"{SHA_PNG}.png"
    assert one["files"][0]["path"] == str(path) and path.read_bytes() == PNG
    assert one["metadata"] == {"net": ["VBUS", "GND"], "k": ["a=b"]}


def test_commits_and_merged_stay_within_their_campaign(env):
    _record(env, {"decisions": [{"title": "mine"}]})
    _record(env, {"decisions": [{"title": "theirs"}]}, state=_state(env, "C-2"))  # same run id
    ATT.link(env.cfg, _state(env), run_id="001", commit=RUN_COMMIT)
    ATT.link(env.cfg, _state(env), merged=MERGE)
    got = {r["title"]: (r["commits"], r["merged"]) for r in ATT.listing(env.cfg)}
    assert got == {"mine": ([RUN_COMMIT], [MERGE]), "theirs": ([], [])}


def test_records_are_oldest_first_across_projects(env):
    for name, ts in (("Aaa", "2026-02-01"), ("Bbb", "2026-01-01")):
        pdir = ATT.project_dir(env.cfg, name)
        pdir.mkdir(parents=True)
        (pdir / "index.jsonl").write_text(
            json.dumps({"owner": "decision", "title": name, "ts": ts}) + "\n{\"torn")
    assert _titles(env) == ["Bbb", "Aaa"]


@pytest.mark.parametrize("args,want", [
    (["--project", "Proj"], ["one", "later"]), (["--project", "Other"], ["two"]),
    (["--project", "proj"], []),
    (["--idea", "idea-7"], ["one"]), (["--spec", "spec-0002"], ["two"]),
    (["--campaign", "C-1"], ["one", "later"]), (["--campaign", "C-2"], ["two"]),
    (["--run", "001"], ["one"]), (["--run", "003"], ["later"]),
    (["--commit", HEAD[:7]], ["one"]), (["--commit", HEAD.upper()], ["one"]),
    (["--commit", RUN_COMMIT[:9]], ["one"]), (["--commit", LATER_COMMIT], ["later"]),
    (["--commit", MERGE], ["one", "later"]),
    (["--commit", "d4d4d4d"], ["two"]), (["--commit", "fffffff"], []),
    (["--meta", "net=VBUS"], ["one", "two"]), (["--meta", "net=GND"], ["one"]),
    (["--meta", "net=VBUS", "--meta", "net=GND"], ["one"]),
    (["--meta", "net=VBUS", "--meta", "part=U3"], []),
    (["--meta", "k=a=b"], ["one"]), (["--meta", "net=vbus"], []), (["--meta", "net=VBU"], []),
    (["--project", "Other", "--meta", "net=GND"], []),
])
def test_each_filter(store, args, want):
    assert _titles(store, *args) == want


@pytest.mark.parametrize("args", [
    ["--commit", "abc123"], ["--commit", "a" * 41], ["--commit", "g" * 7], ["--commit", ""],
    ["--meta", "net"], ["--meta", "=x"], ["--meta", "net="], ["--meta", ""],
    ["--meta", "net=VBUS", "--meta", "bad"]])
def test_a_bad_commit_or_meta_is_a_usage_error(store, args):
    result = _cli(store, *args)
    assert result.exit_code == 2 and args[-2] in result.output, result.output


def test_an_empty_store_lists_nothing_and_creates_nothing(env):
    assert _titles(env) == []
    assert not (env.tmp / "data").exists()


def test_the_command_is_registered():
    from nightwright.cli import cli
    assert "list" in cli.commands["attachments"].commands


def test_reading_changes_nothing(store):
    for lock in (store.tmp / "data").rglob(".lock"):
        lock.unlink()
    before = _snapshot(store)
    ATT.for_campaign(store.cfg, _state(store))
    ATT.for_campaign(store.cfg, _state(store, project="Never"))
    assert ATT.read_picture_by_sha(store.cfg, SHA_PNG) == (PNG, "image/png")
    assert ATT.read_picture_by_sha(store.cfg, "0" * 64) is None
    assert _titles(store, "--commit", MERGE) == ["one", "later"]
    assert _snapshot(store) == before


@pytest.mark.parametrize("name", [None, 7, "", "A" * 64, "0" * 63, "0" * 65, "0" * 64 + "\n",
                                  "../" + "0" * 61])
def test_only_64_lowercase_hex_characters_name_a_picture(env, name):
    assert ATT.read_picture_by_sha(env.cfg, name) is None


@pytest.mark.parametrize("name,incomplete,want", [
    ("run_id", "00", ["001", "002", "003"]), ("run_id", "002", ["002"]),
    ("commit", "", sorted([HEAD, RUN_COMMIT, MERGE, "d4" * 20, LATER_HEAD, LATER_COMMIT])),
    ("commit", "c3", [MERGE]),
    ("meta", "net=", ["net=GND", "net=SDA", "net=VBUS"]), ("meta", "k=", ["k=a=b"])])
def test_the_options_complete_from_the_store(store, name, incomplete, want):
    cmd = attachments_group.commands["list"]
    (param,) = [p for p in cmd.params if p.name == name]
    ctx = click.Context(cmd, obj={**store.cfg, "config_dir": str(store.tmp)})
    before = _snapshot(store)
    assert [i.value for i in param.shell_complete(ctx, incomplete)] == want
    assert _snapshot(store) == before


@pytest.mark.parametrize("args", [["--idea", "IDEA-7"], ["--spec", "SPEC-0001"],
                                  ["--commit", "a" * 7], ["--meta", "net=VBUS"]])
def test_a_record_without_the_filtered_value_does_not_match(env, args):
    _record(env, {"decisions": [{"title": "bare"}]}, state=_state(env, spec=None))
    assert _titles(env) == ["bare"] and _titles(env, *args) == []


@pytest.mark.parametrize("name", ["run_id", "commit", "meta"])
def test_an_empty_store_completes_nothing_and_creates_nothing(env, name):
    cmd = attachments_group.commands["list"]
    (param,) = [p for p in cmd.params if p.name == name]
    ctx = click.Context(cmd, obj={**env.cfg, "config_dir": str(env.tmp)})
    assert param.shell_complete(ctx, "") == []
    assert not (env.tmp / "data").exists()


# ---- records and grouped (SPEC-1000) ----------------------------------------------------------

def test_records_are_every_projects_oldest_first_with_metadata_and_read_only(env):
    stored = {"Aaa": [{"owner": "decision", "title": "new", "ts": "2026-02-01"}],
              "Bbb": [{"owner": "finding", "title": "old", "ts": "2026-01-01", "about": ["U3"]},
                      {"campaign": "C-1", "merged": "abc", "ts": "2026-03-01"}]}
    for name, rows in stored.items():
        pdir = ATT.project_dir(env.cfg, name)
        pdir.mkdir(parents=True)
        (pdir / "index.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows) + "{\"torn")
    before = _snapshot(env)
    got = ATT.records(env.cfg)
    assert [(r["title"], r["metadata"]) for r in got] == [("old", {"about": ["U3"]}), ("new", {})]
    assert _snapshot(env) == before


def test_records_of_a_missing_store_is_empty_and_creates_nothing(env):
    assert ATT.records(env.cfg) == []
    assert not (env.tmp / "data").exists()


def test_grouped_joins_records_of_several_campaigns():
    def rec(owner, campaign, **more):
        return {"owner": owner, "campaign": campaign, "metadata": {}, "files": [], **more}

    def file(sha, caption):
        return {"sha256": sha, "caption": caption, "role": "before", "bytes": 4}

    recs = [rec("finding", "C-1", key="k", title="wrong", severity="nit",
                metadata={"a": ["1"]}, files=[file(SHA_PNG, "first")]),
            rec("decision", "C-1", title="D", reason="why", metadata={"n": ["x"]}),
            rec("finding", "C-2", key="k", title="Wrong", severity="major",
                metadata={"a": ["2", "1"]},
                files=[file(SHA_PNG, "again"), file(SHA_JPG, "new")]),
            rec("decision", "C-2", title="D", reason="why", metadata={"n": ["y"]})]
    before = json.dumps(recs)
    got = ATT.grouped(iter(recs))
    assert got["findings"] == [{
        "key": "k", "title": "Wrong", "severity": "major", "metadata": {"a": ["1", "2"]},
        "files": [{"sha256": SHA_PNG, "caption": "first", "role": "before"},
                  {"sha256": SHA_JPG, "caption": "new", "role": "before"}]}]
    assert got["decisions"] == [{"title": "D", "reason": "why", "metadata": {"n": ["x", "y"]},
                                 "files": []}]
    assert json.dumps(recs) == before


@pytest.mark.parametrize("recs", [
    [], [{"owner": "finding", "key": "k", "title": "bare", "metadata": {}, "files": []}]])
def test_grouped_is_none_without_an_entry(recs):
    assert ATT.grouped(recs) is None


# ---- story_pictures and `nw campaign show` (SPEC-1004) ------------------------------------------

def test_story_pictures_are_the_campaigns_files_and_finding_keys(env):
    _record(env, {"findings": [_finding("Wrong\tnet", files=[("a.png", "Cap", "before")])],
                  "decisions": [{"title": "D", "attachments": [{"path": "b.jpg"}]}]})
    (env.wt / "c.png").write_bytes(PNG + b"other")
    _record(env, {"findings": [_finding("Theirs", files=[("c.png", "", "evidence")])]}, "002",
            state=_state(env, "C-2"))
    before = _snapshot(env)
    got = ATT.story_pictures(env.cfg, _state(env))
    pdir = ATT.project_dir(env.cfg, "Proj")
    png, jpg = str(pdir / (SHA_PNG + ".png")), str(pdir / (SHA_JPG + ".jpg"))
    assert got == {"paths": {SHA_PNG: png, SHA_JPG: jpg},
                   "findings": {("001", "Wrong net"): [
                       {"sha256": SHA_PNG, "role": "before", "caption": "Cap", "path": png}]}}
    assert _snapshot(env) == before
    (pdir / (SHA_PNG + ".png")).unlink()
    gone = ATT.story_pictures(env.cfg, _state(env))
    assert gone["paths"] == {SHA_JPG: jpg}
    assert gone["findings"][("001", "Wrong net")][0]["path"] is None


@pytest.mark.parametrize("index", [None, "{\"torn", "[1]\n{\"owner\": \"finding\", \"campaign\": "
                                   "\"C-1\", \"files\": [3]}\n", "folder"])
def test_story_pictures_of_a_missing_or_broken_index_are_empty(env, index):
    pdir = ATT.project_dir(env.cfg, "Proj")
    if index == "folder":
        (pdir / "index.jsonl").mkdir(parents=True)
    elif index is not None:
        pdir.mkdir(parents=True)
        (pdir / "index.jsonl").write_text(index)
    assert ATT.story_pictures(env.cfg, _state(env)) == {"paths": {}, "findings": {}}
    if index is None:
        assert not (env.tmp / "data").exists()


def test_story_pictures_leave_out_only_what_cannot_be_read(env):
    pdir = ATT.project_dir(env.cfg, "Proj")
    pdir.mkdir(parents=True)
    (pdir / (SHA_PNG + ".png")).write_bytes(PNG)
    good = {"sha256": SHA_PNG, "type": "image/png"}
    base = {"owner": "finding", "campaign": "C-1", "run_id": "001", "title": "T"}
    (pdir / "index.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [
        {**base, "title": "broken", "files": [3]},
        {**base, "files": [{"sha256": "../x", "type": "image/png"},
                           {"sha256": SHA_JPG, "type": "text/plain"}, good]}]))
    got = ATT.story_pictures(env.cfg, _state(env))
    assert list(got["paths"]) == [SHA_PNG] and list(got["findings"]) == [("001", "T")]
    assert [f["sha256"] for f in got["findings"][("001", "T")]] == [SHA_PNG]


REASON = "why " * 499 + "end."


def _shown_campaign(env, monkeypatch):
    """A campaign whose ledger holds a review finding and two decisions with stored pictures."""
    monkeypatch.setattr("nightwright.cli.load_config", lambda: env.cfg)
    monkeypatch.setattr(console, "_width", 80)
    env.cfg.update(timezone="UTC", _tz=ZoneInfo("UTC"), agentic={},
                   config_dir=str(env.tmp / "cfg"), org_files=[], specs_dir=str(env.tmp / "specs"),
                   org_todo_keywords=["TODO", "|", "DONE"], org_idea_keywords=["IDEA", "|"],
                   org_capture_file=str(env.tmp / "inbox.org"),
                   org_ideas_file=str(env.tmp / "ideas.org"))
    state = {**_state(env), "state": "REVIEWING", "profile": "lean", "counters": {}, "cost": {},
             "created_at": "2026-10-25T10:00:00+00:00"}
    S.create_campaign(env.cfg, state)
    finding = _finding("Wrong net", files=[("a.png", "Seen", "evidence")])
    decisions, note = ATT.record(env.cfg, state, "implementer", "001", {
        "findings": [finding],
        "decisions": [{"title": "Layout", "reason": REASON, "metadata": {"net": ["VBUS"]},
                       "attachments": [{"path": "b.jpg", "caption": "Plan", "role": "proposed"}]},
                      {"title": "Second"}]})
    assert note is None, note
    for etype, payload in (
            ("finding", {"persona": "implementer", "run_id": "001", "severity": "major",
                         "title": "Wrong net", "files": ["a.py"]}),
            ("agent_decisions", {"persona": "implementer", "run_id": "001",
                                 "decisions": decisions})):
        S.append_event(env.cfg, "C-1", etype, SC.with_defaults(etype, payload))
    pdir = ATT.project_dir(env.cfg, "Proj")
    return str(pdir / (SHA_PNG + ".png")), str(pdir / (SHA_JPG + ".jpg"))


def _show(*args):
    result = CliRunner().invoke(cli, ["campaign", "show", "C-1", *args])
    assert result.exit_code == 0, result.output
    return result.output


def test_campaign_show_prints_every_picture_path_whole(env, monkeypatch):     # SPEC-1004 AC4
    png, jpg = _shown_campaign(env, monkeypatch)
    assert min(len(png), len(jpg)) > 80
    out = _show("-x").split("\n")
    stripped = [line.strip() for line in out]
    assert f"picture (evidence): {png}" in stripped
    assert f"picture (proposed): {jpg}" in stripped
    assert {"1. Layout", "2. Second", "net: VBUS", "Plan", "Seen"} <= set(stripped)
    assert " ".join(REASON.split()) in " ".join(" ".join(out).split())        # wrapped, not cut
    assert all(len(line) <= 80 for line in out if "why why" in line)
    collapsed = _show()
    assert "implementer reported 2 decisions (001)  [+2]" in collapsed
    assert "decisions=" not in collapsed and "picture (" not in collapsed


def test_campaign_show_json_carries_the_same_facts(env, monkeypatch):         # SPEC-1004 AC6
    png, jpg = _shown_campaign(env, monkeypatch)
    doc = json.loads(_show("--json"))["story"]
    assert doc["schema"] == "nw.campaign.story.v1"
    found = [line for lp in doc["loops"] for g in lp["groups"] for line in g["lines"]]
    [decided] = [line for line in found if "decisions" in line]
    assert decided["decisions"] == [
        {"title": "Layout", "reason": REASON, "metadata": {"net": ["VBUS"]},
         "files": [{"sha256": SHA_JPG, "role": "proposed", "caption": "Plan", "path": jpg}]},
        {"title": "Second", "reason": "", "metadata": {}, "files": []}]
    [pictured] = [x for line in found for x in (line, *line["children"]) if "pictures" in x]
    assert pictured["pictures"] == [
        {"sha256": SHA_PNG, "role": "evidence", "caption": "Seen", "path": png}]


@pytest.mark.parametrize("damage", ["file", "record", "index", "unreadable"])
def test_campaign_show_names_a_missing_picture_by_checksum(env, monkeypatch, damage):  # AC5
    png, jpg = _shown_campaign(env, monkeypatch)
    pdir = ATT.project_dir(env.cfg, "Proj")
    index = pdir / "index.jsonl"
    if damage == "file":
        (pdir / (SHA_JPG + ".jpg")).unlink()
    elif damage == "record":
        index.write_text("".join(line + "\n" for line in index.read_text().splitlines()
                                 if json.loads(line)["owner"] != "decision"))
    else:
        index.unlink()
        if damage == "unreadable":
            index.mkdir()
    out = [line.strip() for line in _show("-x").split("\n")]
    assert f"picture (proposed): {SHA_JPG} (not in the store)" in out
    assert f"picture (proposed): {jpg}" not in out
    assert (f"picture (evidence): {png}" in out) == (damage in ("file", "record"))
