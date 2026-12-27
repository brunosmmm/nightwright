"""SPEC-0738: `spec_lint` and `nw spec lint` report conflicting links, and `nw queue add`,
`nw spec new` and `nw spec reserve` refuse an idea whose spec would fail on one."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from nightwright import identity as ID
from nightwright import org as ORG
from nightwright import outbox_lint as OL
from nightwright import spec_numbers as SN
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.specmeta import split_frontmatter
from nightwright.specs import outbox_dir
from test_agentic_e2e import run_cli
from test_links_at_creation import NEW, OLD, env, idea, prop, write_epic, write_spec  # noqa: F401

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
BODY = ("## Context\n\nc\n\n## Decision\n\nd\n\n## Acceptance criteria\n\n- [ ] (post-merge) a. Check: look\n\n"
        "## Test plan\n\nrun it\n\n{extra}## Definition of done\n\n- [ ] done\n")


# ---- the repository linter ------------------------------------------------------------------------

def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


class Repo:
    """A tree with its own `spec_lint`: epics SPEC-0010 and SPEC-0011, on `main` and a branch."""

    def __init__(self, root, monkeypatch):
        self.root, self.specs = root, root / "docs" / "specs"
        self.specs.mkdir(parents=True)
        spec = importlib.util.spec_from_file_location("spec_lint_738", ROOT / "tools/spec_lint.py")
        self.lint = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.lint)
        monkeypatch.setattr(self.lint, "SPECS", self.specs)
        monkeypatch.setattr(self.lint, "LEDGER", root / "docs" / "LEDGER.md")
        monkeypatch.setattr(self.lint, "SCHEMA", ROOT / "docs/specs/spec.schema.json")
        self.monkeypatch = monkeypatch

    def write(self, num, *, ideas=None, extra="", **fm):
        meta = {"id": f"SPEC-{num}", "title": "t", "status": "accepted", "owner": "user",
                "created": "2026-01-01", "source_idea": "none", "parent": "none"}
        if ideas is not None:
            meta["kind"] = "epic"
            meta.pop("parent")
            extra += ("## Breakdown / sub-specs\n\n"
                      + "".join(f"- [ ] existing {i}\n" for i in ideas) + "\n")
        meta.update(fm)
        path = self.specs / f"{num}-s.md"
        path.write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items() if v is not None)
                        + "---\n" + BODY.format(extra=extra))
        return path

    def commit(self):
        (self.root / "docs" / "LEDGER.md").write_text(f"{self.lint.BEGIN}\n{self.lint.END}\n")
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "base")
        git(self.root, "checkout", "-q", "-b", "work")

    def run(self, capsys, *args):
        """`(exit code, stderr)` of the linter, the ledger refreshed first."""
        self.monkeypatch.setattr("sys.argv", ["spec_lint.py", "--write-ledger"])
        assert self.lint.main() == 0
        self.monkeypatch.setattr("sys.argv", ["spec_lint.py", *args])
        capsys.readouterr()
        code = self.lint.main()
        return code, capsys.readouterr().err


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = Repo(tmp_path / "tree", monkeypatch)
    r.write("0010", ideas=[])
    r.write("0011", ideas=["IDEA-007"])
    return r


def warned(run):
    code, err = run
    return code == 0 and "warning: " in err


@pytest.mark.parametrize("parent", ["SPEC-0010", "none"])
def test_a_new_or_changed_child_is_an_error_and_an_unchanged_one_warns(repo, capsys, parent):
    repo.write("0002", source_idea="idea-7", parent=parent)        # no case, no padding
    repo.commit()
    assert warned(repo.run(capsys))
    path = repo.specs / "0002-s.md"
    path.write_text(path.read_text().replace("\nc\n", "\nchanged\n"))       # uncommitted
    code, err = repo.run(capsys)
    assert code == 1 and "0002-s.md: `parent:" in err and "0011-s.md" in err
    assert "correct `parent:` or remove the Breakdown line" in err
    git(repo.root, "commit", "-aqm", "change")
    assert repo.run(capsys)[0] == 1


def test_an_untracked_spec_is_new(repo, capsys):
    repo.commit()
    repo.write("0002", source_idea="IDEA-007", parent="SPEC-0010")
    assert repo.run(capsys)[0] == 1


def test_only_the_epic_changed(repo, capsys):
    repo.write("0011", ideas=[])
    repo.write("0002", source_idea="IDEA-007", parent="SPEC-0010")
    repo.commit()
    assert repo.run(capsys) == (0, "")
    repo.write("0011", ideas=["IDEA-007"])
    code, err = repo.run(capsys)
    assert code == 1 and "0002-s.md" in err


@pytest.mark.parametrize("changed", ["0010", "0011", None])
def test_two_epics_are_reported_once(repo, capsys, changed):
    repo.write("0010", ideas=["IDEA-7"])
    repo.commit()
    if changed:
        path = repo.specs / f"{changed}-s.md"
        path.write_text(path.read_text().replace("\nc\n", "\nchanged\n"))
    code, err = repo.run(capsys)
    assert code == (1 if changed else 0)
    assert err.count("IDEA-007 is named by the Breakdowns of SPEC-0010") == 1


REMAINDERS = "## Split remainders\n\n- A long remainder title — the scope\n\n"
ALLOWED = [
    ("status: accepted", "status: in-progress"),
    ("---\n## Context", "updated: 2026-02-02\nshort_title: s\nsize: s\ntone: critical\n"
                        "superseded_by: SPEC-0010\n---\n## Context"),
    ("- [ ] done", "- [x] done"),
    ("## Definition", "### Test record (x)\n\nran\n\n### As shipped\n\nyes\n\n## Definition"),
    ("- [ ] done", "- [ ] done\n\n## Clock Log\n\nentry"),
    ("- [ ] done", "- [ ] done\n\n## Post-merge checks\n\n- AC1 — pending — c-1 — look"),
    ("- A long remainder", "- IDEA-900 — A long remainder"),
]


@pytest.mark.parametrize("old,new", ALLOWED)
def test_what_an_implementer_may_change_leaves_a_spec_unchanged(repo, capsys, old, new):
    path = repo.write("0002", source_idea="IDEA-007", parent="SPEC-0010", extra=REMAINDERS)
    repo.commit()
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))
    assert warned(repo.run(capsys))


def test_a_stamp_on_a_wrapped_title_is_unchanged(repo, capsys):
    path = repo.write("0002", source_idea="IDEA-007", parent="SPEC-0010",
                      extra="## Split remainders\n\n- A long\n  remainder — the scope\n\n")
    repo.commit()
    path.write_text(path.read_text().replace("- A long", "- IDEA-900 — A long"))
    assert warned(repo.run(capsys))


def test_a_stamp_on_a_truncated_title_is_unchanged(repo, capsys):
    """The close step stamps only the first physical line, which may hold part of the title."""
    path = repo.write("0002", source_idea="IDEA-007", parent="SPEC-0010",
                      extra="## Split remainders\n\n- A long remainder\n  title — the scope\n\n")
    repo.commit()
    path.write_text(path.read_text().replace("- A long remainder\n",
                                             "- IDEA-900 — A long remainder\n"))
    assert warned(repo.run(capsys))
    # the id is all that may differ: dropping the rest of the line with it is an edit
    path.write_text(path.read_text().replace("\n  title — the scope", ""))
    assert repo.run(capsys)[0] == 1


@pytest.mark.parametrize("old,new", [
    ("source_idea: IDEA-007\n", "source_idea: IDEA-007\ndepends_on: [SPEC-0010]\n"),
    ("- A long remainder", "- IDEA-900 — Another remainder")])
def test_any_other_edit_changes_a_spec(repo, capsys, old, new):
    path = repo.write("0002", source_idea="IDEA-007", parent="SPEC-0010", extra=REMAINDERS)
    repo.commit()
    path.write_text(path.read_text().replace(old, new))
    assert repo.run(capsys)[0] == 1


def test_adding_a_link_key_is_a_change(repo, capsys):
    path = repo.write("0002", source_idea="IDEA-007", parent=None)
    repo.commit()
    path.write_text(path.read_text().replace("---\n## Context", "parent: none\n---\n## Context"))
    code, err = repo.run(capsys)
    assert code == 1 and "`parent: none` conflicts" in err


def test_a_copy_of_the_links_of_a_base_spec_only_warns(repo, capsys):
    repo.write("0002", source_idea="IDEA-007", parent="SPEC-0010")
    repo.commit()
    repo.write("0003", source_idea="IDEA-007", parent="SPEC-0010")
    assert warned(repo.run(capsys))
    repo.write("0003", source_idea="IDEA-007", parent="none")
    assert repo.run(capsys)[0] == 1


def test_base_option(repo, capsys):
    repo.commit()
    repo.write("0002", source_idea="IDEA-007", parent="SPEC-0010")
    git(repo.root, "add", "-A")
    git(repo.root, "commit", "-qm", "child")
    assert repo.run(capsys, "--base", "main")[0] == 1
    assert warned(repo.run(capsys, "--base", "HEAD"))
    code, err = repo.run(capsys, "--base", "no-such-ref")
    assert code == 1 and "--base no-such-ref" in err


def test_a_stale_local_main_does_not_move_the_default_base_back(repo, capsys):
    repo.commit()
    repo.write("0002", source_idea="IDEA-007", parent="SPEC-0010")
    git(repo.root, "add", "-A")
    git(repo.root, "commit", "-qm", "child")
    assert repo.run(capsys)[0] == 1
    git(repo.root, "update-ref", "refs/remotes/origin/main", "HEAD")   # `main` stays behind
    assert warned(repo.run(capsys))


@pytest.mark.parametrize("kind,why", [("no_git", "not a git repository"),
                                      ("no_ref", "no merge base"),
                                      ("no_binary", "git is missing")])
def test_without_a_base_every_conflict_warns_and_says_why(repo, capsys, monkeypatch, kind, why):
    repo.write("0002", source_idea="IDEA-007", parent="SPEC-0010")
    if kind == "no_git":
        (repo.root / "docs" / "LEDGER.md").write_text(f"{repo.lint.BEGIN}\n{repo.lint.END}\n")
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(repo.root.parent))
    else:
        repo.commit()
        git(repo.root, "branch", "-qD", "main")
    if kind == "no_binary":
        monkeypatch.setattr(repo.lint.shutil, "which", lambda name: None)
    code, err = repo.run(capsys)
    assert code == 0 and "`parent: SPEC-0010` conflicts" in err
    assert "no base was found" in err and why in err


# ---- the outbox -----------------------------------------------------------------------------------

def outbound(directory, num, *, created, ideas=None, **fm):
    meta = {"id": f"ACME-{num}", "title": "t", "status": "draft", "owner": "user",
            "created": created, "target_project": "acme", "source_idea": "none",
            "parent": "none", **fm}
    body = BODY.format(extra="")
    if ideas is not None:
        meta["kind"] = "epic"
        body += "## Breakdown / sub-specs\n\n" + "".join(f"- [ ] existing {i}\n" for i in ideas)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"ACME-{num}-s.md").write_text(
        "---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items()) + "---\n" + body)


def conflicts(report):
    return {f.id: [p.severity for p in f.errors + f.warnings if p.code == "link-conflict"]
            for f in report.files}


@pytest.mark.parametrize("created,severity", [(NEW, "error"), (OLD, "warning")])
def test_outbox_parent_conflict(env, monkeypatch, capsys, created, severity):
    cfg, _, _ = env
    root = outbox_dir(cfg)
    outbound(root / "acme", "0001", created=OLD, ideas=["IDEA-007"])
    outbound(root / "acme", "0002", created=created, source_idea="IDEA-7")
    outbound(root / "acme", "0003", created=NEW)
    for oid, expected in (("ACME-0001", [severity]), ("ACME-0002", [severity]), ("ACME-0003", [])):
        r = run_cli(cfg, monkeypatch, ["spec", "lint", oid, "--json"])
        [row] = json.loads(r.stdout)["files"]
        got = [kind for kind in ("errors", "warnings")
               for p in row[kind] if p["code"] == "link-conflict"]
        assert got == [f"{s}s" for s in expected], (oid, row)
    assert conflicts(OL.lint_outbox(root)) == {
        "ACME-0001": [severity], "ACME-0002": [severity], "ACME-0003": []}
    lint = Repo(root.parent / "unused", monkeypatch).lint
    monkeypatch.setattr("sys.argv", ["spec_lint.py", "--outbox", str(root)])
    capsys.readouterr()
    lint.main()
    assert f"{severity} [link-conflict]" in capsys.readouterr().out


def test_outbox_two_epics(env):
    cfg, _, _ = env
    directory = outbox_dir(cfg) / "acme"
    outbound(directory, "0001", created=OLD, ideas=["IDEA-007"])
    outbound(directory, "0002", created=NEW, ideas=["IDEA-007"])
    outbound(directory, "0003", created=NEW)
    for num, expected in (("0001", ["error"]), ("0002", ["error"]), ("0003", [])):
        [got] = conflicts(OL.lint_files([directory / f"ACME-{num}-s.md"])).values()
        assert got == expected


# ---- refusal at creation --------------------------------------------------------------------------

def refused(cfg, monkeypatch, specs, args, needle):
    before = sorted(specs.iterdir())
    r = run_cli(cfg, monkeypatch, args)
    out = " ".join(r.output.split())
    assert r.exit_code != 0 and needle in out, r.output
    assert sorted(specs.iterdir()) == before
    assert SN.list_reservations(cfg) == [] and S.list_campaigns(cfg) == []


COMMANDS = [["queue", "add", "@", "--yes"], ["spec", "new", "--from-idea", "@"],
            ["spec", "reserve", "--from-idea", "@"]]


@pytest.mark.parametrize("command", COMMANDS, ids=["queue", "new", "reserve"])
@pytest.mark.parametrize("created", [NEW, OLD])
def test_a_conflict_is_refused_at_any_age(env, monkeypatch, command, created):
    cfg, specs, _ = env
    iid = idea(cfg, created, epic="SPEC-0010")
    write_epic(specs, "SPEC-0011", iid)
    args = [iid if a == "@" else a for a in command]
    refused(cfg, monkeypatch, specs, args, f"nw idea epic {iid} --set SPEC-0011) or remove the "
                                           "Breakdown line of SPEC-0011 that names it")
    write_epic(specs, "SPEC-0010", iid)
    refused(cfg, monkeypatch, specs, args, "from all but one of SPEC-0010, SPEC-0011")


@pytest.mark.parametrize("command", COMMANDS, ids=["queue", "new", "reserve"])
@pytest.mark.parametrize("flags", [["--set-epic", "SPEC-0010"], ["--no-epic"]],
                         ids=["set", "none"])
def test_an_epic_flag_against_a_breakdown_is_refused_on_an_old_idea(env, monkeypatch, command,
                                                                    flags):
    cfg, specs, _ = env
    iid = idea(cfg, OLD)
    write_epic(specs, "SPEC-0011", iid)
    args = [iid if a == "@" else a for a in command]
    refused(cfg, monkeypatch, specs, args + flags, "conflicting epics (breakdown SPEC-0011, :EPIC:")
    assert prop(cfg, iid) is None


@pytest.mark.parametrize("command", COMMANDS[1:], ids=["new", "reserve"])
def test_an_accepted_idea_gives_a_spec_without_a_conflict(env, monkeypatch, command):
    cfg, specs, _ = env
    iid = idea(cfg, OLD, epic="spec-0011")
    write_epic(specs, "SPEC-0011", iid)
    before = set(specs.iterdir())
    r = run_cli(cfg, monkeypatch, [iid if a == "@" else a for a in command])
    assert r.exit_code == 0, r.output
    if command[1] == "reserve":
        assert "parent: SPEC-0011" in r.stderr
        return
    [made] = set(specs.iterdir()) - before
    rows = [(p.name, *split_frontmatter(p.read_text())) for p in specs.glob("[0-9]*.md")]
    assert split_frontmatter(made.read_text())[0]["parent"] == "SPEC-0011"
    assert OL.spec_links.link_conflicts(rows) == []


def test_an_unpadded_epic_would_be_written_as_none_and_is_refused(env, monkeypatch):
    cfg, specs, _ = env
    iid = idea(cfg, OLD, epic="SPEC-11")
    write_epic(specs, "SPEC-0011", iid)
    refused(cfg, monkeypatch, specs, ["spec", "new", "--from-idea", iid],
            f"nw idea epic {iid} --set SPEC-0011")


def test_target_other_than_the_ideas_project_is_refused(env, monkeypatch):
    """A bare `SPEC-` id means the idea's project's spec, so `breakdown_epic` gives no parent and
    the spec would say `none`."""
    cfg, specs, _ = env
    iid = idea(cfg)
    directory = outbox_dir(cfg) / "boardwright"
    directory.mkdir(parents=True)
    bare = write_epic(directory, "SPEC-0050", iid).rename(directory / "SPEC-0050-s.md")
    before = sorted(directory.iterdir())
    r = run_cli(cfg, monkeypatch, ["spec", "new", "--target", "boardwright", "--from-idea", iid])
    out = " ".join(r.output.split())
    assert r.exit_code != 0 and "conflicting epics (breakdown SPEC-0050, parent none)" in out, out
    assert sorted(directory.iterdir()) == before
    # an outbox id is one epic everywhere: it is written as the parent, so nothing conflicts
    bare.unlink()
    write_epic(directory, "BOARDWRIGHT-0001", iid).rename(directory / "BOARDWRIGHT-0001-s.md")
    r = run_cli(cfg, monkeypatch, ["spec", "new", "--target", "boardwright", "--from-idea", iid])
    assert r.exit_code == 0, r.output
    [made] = set(directory.glob("BOARDWRIGHT-0002-*.md"))
    assert split_frontmatter(made.read_text())[0]["parent"] == "BOARDWRIGHT-0001"


def test_a_reused_id_is_read_by_its_string(env):
    """The epic's line means a newer heading to `_carriers_for`, yet the linters see the id."""
    cfg, specs, _ = env
    iid = idea(cfg, "2026-05-01")
    capture = Path(cfg["org_ideas_file"])
    (capture.parent / "zz_archive.org").write_text(
        f"* IDEA Another thing\n:PROPERTIES:\n:ID: {iid}\n:CREATED: [2026-05-30 Sat 10:00]\n"
        ":END:\n")
    ORG.invalidate_tasks_cache()
    write_epic(specs, "SPEC-0011", iid)
    index = ID.Index(cfg)
    task = min(index.ideas[iid], key=lambda t: t.properties["CREATED"])
    assert index._carriers_for(index.specs["Meta-Tools", "SPEC-0011"], iid) != [task]
    assert ID.breakdown_epic(index, task, "Meta-Tools") is None
    with pytest.raises(ValueError, match="conflicting epics"):
        Q.check_idea_links(index, task, set_epic=None, project="Meta-Tools")
