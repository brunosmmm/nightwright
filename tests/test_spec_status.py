"""SPEC-0179: `set_spec_status` / `spec_status` and `nw spec status`."""
import json
import os
import pathlib
import subprocess

import click
import pytest
from click.testing import CliRunner

from nightwright.cli import cli
from nightwright.specs import SPEC_STATUSES, set_spec_status, spec_status

pytestmark = pytest.mark.fast

TEMPLATE = pathlib.Path(__file__).resolve().parent.parent / "docs/specs/TEMPLATE.md"


def _spec(tmp_path, *, updated=None, name="0179-demo.md"):
    text = TEMPLATE.read_text(encoding="utf-8").replace("id: SPEC-NNNN", "id: SPEC-0179", 1)
    text = text.replace("created: YYYY-MM-DD", "created: 2026-10-01", 1)
    if updated:
        text = text.replace("# updated: YYYY-MM-DD", f"updated: {updated}", 1)
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path, text


def _changed(before, after):
    b, a = before.splitlines(), after.splitlines()
    return [x for x in a if x not in b], [x for x in b if x not in a]


def test_set_status_inserts_updated_after_created(tmp_path):
    path, before = _spec(tmp_path)
    assert set_spec_status(path, "in-progress", today="2026-10-25") == ("draft", "in-progress")
    after = path.read_text(encoding="utf-8")
    added, removed = _changed(before, after)
    assert added == ["status: in-progress", "updated: 2026-10-25"]
    assert removed == ["status: draft"]
    lines = after.splitlines()
    assert lines[lines.index("created: 2026-10-01") + 1] == "updated: 2026-10-25"
    assert len(after.splitlines()) == len(before.splitlines()) + 1


def test_set_status_replaces_existing_updated(tmp_path):
    path, before = _spec(tmp_path, updated="2026-10-02")
    set_spec_status(path, "done", today="2026-10-25")
    added, removed = _changed(before, path.read_text(encoding="utf-8"))
    assert added == ["status: done", "updated: 2026-10-25"]
    assert removed == ["status: draft", "updated: 2026-10-02"]


def test_same_status_refreshes_updated(tmp_path):
    path, before = _spec(tmp_path, updated="2026-10-02")
    assert set_spec_status(path, "draft", today="2026-10-25") == ("draft", "draft")
    added, removed = _changed(before, path.read_text(encoding="utf-8"))
    assert added == ["updated: 2026-10-25"] and removed == ["updated: 2026-10-02"]


def test_rest_of_file_byte_identical_and_crlf_preserved(tmp_path):
    path, before = _spec(tmp_path)
    path.write_bytes(before.replace("\n", "\r\n").encode())
    set_spec_status(path, "accepted", today="2026-10-25")
    raw = path.read_bytes().decode()
    assert "\n" not in raw.replace("\r\n", "")
    expected = before.replace("status: draft", "status: accepted", 1)
    expected = expected.replace("created: 2026-10-01\n", "created: 2026-10-01\nupdated: 2026-10-25\n", 1)
    assert raw == expected.replace("\n", "\r\n")


def test_default_today_is_iso_date(tmp_path):
    path, _ = _spec(tmp_path)
    set_spec_status(path, "proposed")
    assert len(spec_status(path)["updated"]) == 10


def test_errors(tmp_path):
    path, _ = _spec(tmp_path)
    with pytest.raises(ValueError, match="invalid status"):
        set_spec_status(path, "bogus")
    bare = tmp_path / "bare.md"
    bare.write_text("# no frontmatter\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no frontmatter"):
        set_spec_status(bare, "done")
    nostatus = tmp_path / "nostatus.md"
    nostatus.write_text("---\nid: SPEC-1\ncreated: 2026-10-01\n---\nbody\n", encoding="utf-8")
    with pytest.raises(ValueError, match="status"):
        set_spec_status(nostatus, "done")


def test_spec_status_reads(tmp_path):
    path, _ = _spec(tmp_path, updated="2026-10-02")
    assert spec_status(path) == {"status": "draft", "updated": "2026-10-02"}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    specs = tmp_path / "specs"
    specs.mkdir()
    _spec(specs)
    c = {"specs_dir": str(specs), "outbox_dir": str(tmp_path / "outbox")}
    monkeypatch.setattr("nightwright.cli.load_config", lambda: c)
    return c


def test_cli_show_and_set(cfg, tmp_path):
    r = CliRunner().invoke(cli, ["spec", "status", "SPEC-0179"])
    assert r.exit_code == 0, r.output
    assert "SPEC-0179" in r.output and "draft" in r.output and "→" not in r.output
    r = CliRunner().invoke(cli, ["spec", "status", "SPEC-0179", "--set", "in-progress"])
    assert r.exit_code == 0, r.output
    assert "draft → in-progress" in r.output
    assert spec_status(tmp_path / "specs/0179-demo.md")["status"] == "in-progress"


def test_cli_json(cfg, tmp_path):
    r = CliRunner().invoke(cli, ["spec", "status", "SPEC-0179", "--set", "done", "--json"])
    assert r.exit_code == 0, r.output
    d = json.loads(r.output)
    assert d["schema"] == "nw.spec.status.v1" and d["id"] == "SPEC-0179"
    assert d["status"] == "done" and d["path"].endswith("0179-demo.md") and d["updated"]


def test_cli_errors(cfg):
    r = CliRunner().invoke(cli, ["spec", "status", "SPEC-9999"])
    assert r.exit_code != 0 and "no spec file" in r.output
    r = CliRunner().invoke(cli, ["spec", "status", "SPEC-0179", "--set", "bogus"])
    assert r.exit_code == 2 and "Invalid value" in r.output


def test_set_option_is_choice_of_schema_enum():
    cmd = cli.commands["spec"].commands["status"]
    opt = next(p for p in cmd.params if p.name == "new_status")
    assert isinstance(opt.type, click.Choice) and tuple(opt.type.choices) == SPEC_STATUSES


# ---- SPEC-0732: a spec that is only on a campaign branch -------------------------------------

def _git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       capture_output=True, text=True, check=True)
    return r.stdout.strip()


def _write_spec(checkout, name, status="accepted"):
    path = checkout / "docs/specs" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nid: SPEC-{name[:4]}\nstatus: {status}\ncreated: 2026-10-01\n"
                    f"updated: 2026-10-02\n---\nbody\n", encoding="utf-8")
    return path


def _commit(checkout, when="2026-10-03T00:00:00"):
    _git(checkout, "add", "-A")
    subprocess.run(["git", "-C", str(checkout), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-qm", "x", "--allow-empty"], check=True,
                   env={**os.environ, "GIT_COMMITTER_DATE": when})


class World:
    def __init__(self, tmp_path, cfg):
        self.tmp, self.cfg = tmp_path, cfg
        self.repos = {"Meta-Tools": tmp_path / "internal", "Other": tmp_path / "other"}
        for repo in self.repos.values():
            repo.mkdir()
            _git(repo, "init", "-q", "-b", "main")
            _write_spec(repo, "0001-base.md", "done")
            _commit(repo, "2026-10-01T00:00:00")

    def worktree(self, branch, project="Meta-Tools"):
        path = self.tmp / "wt" / project / branch.replace("/", "-")
        _git(self.repos[project], "worktree", "add", "-q", "-b", branch, str(path))
        return path

    def campaign(self, cid, project="Meta-Tools", *, state="IMPLEMENTING", spec_id=None,
                 created="2026-10-02", branch=None, **extra):
        """A campaign record with a real worktree on `nw/<cid>`; returns the worktree."""
        branch = branch or f"nw/{cid}"
        wt = self.worktree(branch, project)
        record = {"id": cid, "project": project, "state": state, "spec_id": spec_id,
                  "created_at": created, "repo": {"root": str(self.repos[project]),
                                                  "worktree": str(wt), "branch": branch},
                  **extra}
        path = pathlib.Path(self.cfg["data_dir"]) / "agentic/campaigns" / cid / "state.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(record), encoding="utf-8")
        return wt

    def remove(self, wt, project="Meta-Tools"):
        _git(self.repos[project], "worktree", "remove", "--force", str(wt))


@pytest.fixture
def world(tmp_path, monkeypatch):
    c = {"specs_dir": str(tmp_path / "internal/docs/specs"), "outbox_dir": str(tmp_path / "outbox"),
         "data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
         "outbox_targets": {"Other": {"repo_path": str(tmp_path / "other")}}}
    monkeypatch.setattr("nightwright.cli.load_config", lambda: c)
    monkeypatch.delenv("NW_CAMPAIGN", raising=False)
    w = World(tmp_path, c)
    monkeypatch.chdir(w.repos["Meta-Tools"])
    return w


def _status(*args, spec_id="SPEC-0002"):
    return CliRunner().invoke(cli, ["spec", "status", spec_id, *args])


def _json(spec_id="SPEC-0002"):
    r = _status("--json", spec_id=spec_id)
    assert r.exit_code == 0, r.output
    return json.loads(r.output)


@pytest.mark.parametrize("committed", [False, True])
def test_live_worktree_hit(world, committed):
    wt = world.campaign("c1", spec_id="SPEC-0002")
    path = _write_spec(wt, "0002-new.md", "proposed")
    if committed:
        _commit(wt)
    d = _json()
    assert (d["status"], d["updated"], d["branch"], d["campaign"]) == (
        "proposed", "2026-10-02", "nw/c1", "c1")
    assert d["path"] == str(path.resolve())
    r = _status()
    assert r.exit_code == 0, r.output
    assert r.output == "SPEC-0002  proposed  branch nw/c1 · campaign c1\n"


def test_branch_only_hit(world):
    done = world.campaign("c1", state="MERGED", spec_id="SPEC-0002")
    _write_spec(done, "0002-new.md", "done")
    _commit(done)
    world.remove(done)
    d = _json()
    assert (d["status"], d["branch"], d["campaign"]) == ("done", "nw/c1", "c1")
    assert d["path"] == "nw/c1:docs/specs/0002-new.md"

    loose = world.worktree("nw/loose")
    _write_spec(loose, "0003-loose.md")
    _commit(loose)
    world.remove(loose)
    d = _json("SPEC-0003")
    assert (d["branch"], d["campaign"]) == ("nw/loose", None)
    assert d["path"] == "nw/loose:docs/specs/0003-loose.md"
    r = _status(spec_id="SPEC-0003")
    assert r.output == "SPEC-0003  accepted  branch nw/loose · no campaign\n"


def test_checkout_hit_is_unchanged_and_writable(world):
    wt = world.campaign("c1", spec_id="SPEC-0001")
    _write_spec(wt, "0001-base.md", "proposed")
    path = world.repos["Meta-Tools"] / "docs/specs/0001-base.md"
    d = _json("SPEC-0001")
    assert (d["status"], d["path"], d["branch"], d["campaign"]) == ("done", str(path), None, None)
    r = _status("--set", "in-progress", spec_id="SPEC-0001")
    assert r.exit_code == 0, r.output
    assert spec_status(path)["status"] == "in-progress"


@pytest.mark.parametrize("live", [True, False])
def test_set_is_refused_on_a_fallback_hit(world, live):
    wt = world.campaign("c1", state="IMPLEMENTING" if live else "ABANDONED", spec_id="SPEC-0002")
    path = _write_spec(wt, "0002-new.md")
    _commit(wt)
    before, head = path.read_bytes(), _git(world.repos["Meta-Tools"], "rev-parse", "nw/c1")
    if not live:
        world.remove(wt)
    r = _status("--set", "done")
    assert r.exit_code != 0
    assert ("SPEC-0002 is only on branch nw/c1 (campaign c1); --set does not write there"
            in r.output)
    assert _git(world.repos["Meta-Tools"], "rev-parse", "nw/c1") == head
    if live:
        assert path.read_bytes() == before


@pytest.mark.parametrize("own, foreign", [("Meta-Tools", "Other"), ("Other", "Meta-Tools")])
def test_other_project_is_never_reported(world, monkeypatch, own, foreign):
    theirs = world.campaign("theirs", foreign, spec_id="SPEC-0002")
    _write_spec(theirs, "0002-theirs.md")
    _commit(theirs)
    monkeypatch.chdir(world.repos[own])
    r = _status()
    assert r.exit_code != 0 and "theirs" not in r.output, r.output

    mine = world.campaign("mine", own, spec_id="SPEC-0002")
    _write_spec(mine, "0002-mine.md", "draft")
    d = _json()
    assert (d["campaign"], d["status"]) == ("mine", "draft")


@pytest.mark.parametrize("claim", [
    {"spec_id": "SPEC-0002"}, {"spec": {"id": "SPEC-0002"}},
    {"split": {"parts": [{"spec_id": "SPEC-0002"}]}}])
@pytest.mark.parametrize("live", [True, False])
def test_owner_outranks_other_copies(world, claim, live):
    owner = world.campaign("own", state="IMPLEMENTING" if live else "MERGED",
                           created="2026-10-02", **claim)
    _write_spec(owner, "0002-new.md", "in-progress")
    _commit(owner, "2026-10-02T00:00:00")
    if not live:
        world.remove(owner)
    other = world.campaign("later", created="2026-10-09")
    _write_spec(other, "0002-new.md", "draft")
    _commit(other, "2026-10-09T00:00:00")
    d = _json()
    assert (d["campaign"], d["status"]) == ("own", "in-progress")


def test_project_of_nw_campaign_wins_over_cwd(world, monkeypatch):
    for cid, project in (("mine", "Other"), ("theirs", "Meta-Tools")):
        wt = world.campaign(cid, project, spec_id="SPEC-0002")
        _write_spec(wt, f"0002-{cid}.md")
    world.campaign("runner", "Other", created="2026-10-01")    # does not hold the spec itself
    monkeypatch.setenv("NW_CAMPAIGN", "runner")
    assert _json()["campaign"] == "mine"


def test_lower_rank_file_name_is_ignored(world):
    _write_spec(world.campaign("own", spec_id="SPEC-0002"), "0002-new.md", "in-progress")
    other = world.campaign("later", created="2026-10-09")
    _write_spec(other, "0002-other.md", "draft")
    _commit(other)
    d = _json()
    assert (d["campaign"], d["status"]) == ("own", "in-progress")


def test_newest_campaign_wins_among_other_worktrees(world):
    for cid, created, status in (("z-old", "2026-10-02", "draft"),
                                 ("a-new", "2026-10-09", "proposed")):
        _write_spec(world.campaign(cid, created=created), "0002-new.md", status)
    d = _json()
    assert (d["campaign"], d["status"]) == ("a-new", "proposed")


def test_newest_commit_wins_among_other_branches(world):
    # refname order is the reverse of commit order, so only the date decides
    for branch, when, status in (("nw/a-old", "2026-10-02T00:00:00", "draft"),
                                 ("nw/z-new", "2026-10-09T00:00:00", "proposed")):
        wt = world.worktree(branch)
        _write_spec(wt, "0002-new.md", status)
        _commit(wt, when)
        world.remove(wt)
    d = _json()
    assert (d["branch"], d["status"]) == ("nw/z-new", "proposed")


def test_other_live_worktree_beats_other_branch(world):
    branch = world.worktree("nw/loose")
    _write_spec(branch, "0002-new.md", "draft")
    _commit(branch, "2026-10-09T00:00:00")
    world.remove(branch)
    _write_spec(world.campaign("c1"), "0002-new.md", "proposed")
    d = _json()
    assert (d["campaign"], d["status"]) == ("c1", "proposed")


@pytest.mark.parametrize("state", ["MERGED", "ABANDONED"])
def test_leftover_worktree_of_a_terminal_campaign_is_not_read(world, state):
    wt = world.campaign("c1", state=state, spec_id="SPEC-0002")
    _write_spec(wt, "0002-new.md", "draft")
    assert _status().exit_code != 0                  # uncommitted only: nowhere to be found
    _commit(wt)
    _write_spec(wt, "0002-new.md", "proposed")       # newer, but only in the leftover worktree
    d = _json()
    assert (d["path"], d["status"]) == ("nw/c1:docs/specs/0002-new.md", "draft")


def test_different_file_names_are_refused(world):
    for cid, name in (("c1", "0002-one.md"), ("c2", "0002-two.md")):
        _write_spec(world.campaign(cid, spec_id="SPEC-0002"), name)
    r = _status()
    assert r.exit_code != 0
    out = " ".join(r.output.split())
    assert "0002-one.md on nw/c1 (campaign c1)" in out
    assert "0002-two.md on nw/c2 (campaign c2)" in out


def test_found_nowhere_and_help(world):
    world.campaign("c1")
    r = _status(spec_id="SPEC-9999")
    out = " ".join(r.output.split())
    assert r.exit_code != 0 and "no spec file found for 'SPEC-9999'" in out
    assert "not on a live campaign worktree or nw/* branch either" in out
    r = _status(spec_id="PROJ-0002")                 # not a bare id: the message is unchanged
    assert r.exit_code != 0 and "nw/*" not in r.output, r.output
    r = CliRunner().invoke(cli, ["spec", "status", "--help"])
    out = " ".join(r.output.split())
    assert "live campaign worktrees and local nw/* branches" in out
    assert "--set is refused on such a copy" in out
