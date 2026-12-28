"""SPEC-0117: nw spec verify mechanical DoD audit."""
import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner
from identity_fixtures import Store

from nightwright import verify as V
from nightwright.cli import cli
from nightwright.verify import verify_spec

pytestmark = pytest.mark.fast


def _write_spec(specs_dir: Path, num: str, body: str, **fm):
    fm_lines = ["---", f"id: SPEC-{num}", f'title: "t{num}"',
                f"status: {fm.get('status', 'accepted')}", "owner: t",
                f"created: 2026-08-04"]
    if "kind" in fm:
        fm_lines.append(f"kind: {fm['kind']}")
    if "parent" in fm:
        fm_lines.append(f"parent: {fm['parent']}")
    fm_lines.append("---")
    path = specs_dir / f"{num}-t.md"
    path.write_text("\n".join(fm_lines) + "\n\n" + body + "\n", encoding="utf-8")
    return path


@pytest.fixture
def cfg_specs(tmp_path, monkeypatch):
    specs = tmp_path / "specs"
    specs.mkdir()
    cfg = {
        "specs_dir": str(specs),
        "_root": str(tmp_path),
        "data_dir": str(tmp_path / "data"),
    }
    return cfg, specs


def test_verify_pass_done_feature(cfg_specs):
    cfg, specs = cfg_specs
    _write_spec(specs, "9001", """## Context
x
## Acceptance criteria
- [x] one
## Test plan
- run tests
## Open questions
(none)
""", status="done")
    report = verify_spec(cfg, "SPEC-9001")
    assert report["schema"] == "nw.spec.verify.v1"
    assert report["ok"] is True
    assert report["judgment"]
    assert all(c["status"] != "fail" for c in report["checks"])


def test_verify_fail_unchecked_ac_when_done(cfg_specs):
    cfg, specs = cfg_specs
    _write_spec(specs, "9002", """## Acceptance criteria
- [ ] missing
## Test plan
ok
""", status="done")
    report = verify_spec(cfg, "SPEC-9002")
    assert report["ok"] is False
    assert any(c["name"] == "acceptance" and c["status"] == "fail" for c in report["checks"])


def test_verify_fail_missing_test_plan(cfg_specs):
    cfg, specs = cfg_specs
    _write_spec(specs, "9003", """## Acceptance criteria
- [x] a
## Open questions
(none)
""", status="accepted")
    report = verify_spec(cfg, "SPEC-9003")
    assert report["ok"] is False
    assert any(c["name"] == "test_plan" and c["status"] == "fail" for c in report["checks"])


def test_verify_epic_unfinished_child(cfg_specs):
    cfg, specs = cfg_specs
    _write_spec(specs, "9004", """## Acceptance criteria
- [x] epic outcome
## Breakdown / sub-specs
- [x] child
## Test plan
integration
## Open questions
(none)
""", status="done", kind="epic")
    _write_spec(specs, "9005", """## Acceptance criteria
- [x] c
## Test plan
t
""", status="accepted", parent="SPEC-9004")
    report = verify_spec(cfg, "SPEC-9004")
    assert report["ok"] is False
    assert any(c["name"] == "epic_children" and c["status"] == "fail" for c in report["checks"])


@pytest.mark.parametrize("epic_status, children, want, message", [
    ("done", ("done", "superseded", "rejected"), "pass",
     "3 children decided (2 delivered, 1 rejected)"),
    ("done", ("rejected", "rejected"), "fail", "every child was rejected"),
    ("accepted", ("rejected",), "warn", "every child was rejected"),
    ("done", ("done", "rejected", "accepted"), "fail", "unfinished children: SPEC-9102=accepted"),
    ("accepted", ("done", "accepted"), "warn", "unfinished children: SPEC-9101=accepted"),
])
def test_verify_epic_children_with_rejected(cfg_specs, epic_status, children, want, message):
    cfg, specs = cfg_specs
    _write_spec(specs, "9004", "## Test plan\nintegration\n", status=epic_status, kind="epic")
    for i, status in enumerate(children):
        _write_spec(specs, f"910{i}", "## Test plan\nt\n", status=status, parent="SPEC-9004")
    check = next(c for c in verify_spec(cfg, "SPEC-9004")["checks"] if c["name"] == "epic_children")
    assert check["status"] == want
    assert message in check.values()


def _outbound(cfg, tmp_path, *, repo_ac="[ ]", outbox_ac="[x]"):
    """An outbox `ACME-0001` and its copy in the project's repo, told apart by the criterion."""
    repo_copy = tmp_path / "acme" / "docs" / "specs" / "ACME-0001-t.md"
    outbox = Path(cfg["data_dir"]) / "outbox" / "acme" / "ACME-0001-t.md"
    for path, box in ((repo_copy, repo_ac), (outbox, outbox_ac)):
        path.parent.mkdir(parents=True)
        path.write_text("---\nid: ACME-0001\nstatus: done\n"
                        f"target_spec_path: {repo_copy}\n---\n\n"
                        f"## Acceptance criteria\n- {box} a\n## Test plan\nt\n")
    return repo_copy, outbox


def test_verify_outbound_audits_the_copy_in_the_repo(cfg_specs, tmp_path):
    cfg, _ = cfg_specs
    repo_copy, _outbox = _outbound(cfg, tmp_path)
    report = verify_spec(cfg, "ACME-0001")
    assert report["schema"] == "nw.spec.verify.v1" and report["id"] == "ACME-0001"
    assert report["path"] == str(repo_copy) and report["ok"] is False


@pytest.mark.parametrize("gone", ["file", "line"])
def test_verify_outbound_falls_back_to_the_outbox_copy(cfg_specs, tmp_path, gone):
    cfg, _ = cfg_specs
    repo_copy, outbox = _outbound(cfg, tmp_path)
    if gone == "file":
        repo_copy.unlink()
    else:                                                       # never exported
        outbox.write_text(outbox.read_text().replace(f"target_spec_path: {repo_copy}\n", ""))
    report = verify_spec(cfg, "ACME-0001")
    assert report["path"] == str(outbox) and report["ok"] is True


def test_verify_unknown_outbound_id_is_named(cfg_specs, monkeypatch):
    cfg, _ = cfg_specs
    with pytest.raises(ValueError, match="EXAMPLE-0001"):
        verify_spec(cfg, "EXAMPLE-0001")
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    r = CliRunner().invoke(cli, ["spec", "verify", "EXAMPLE-0001"])
    assert r.exit_code == 1 and "EXAMPLE-0001" in r.output, r.output


@pytest.mark.parametrize("repo_ac, code", [("[ ]", 1), ("[x]", 0)])
def test_cli_verify_outbound_strict(cfg_specs, monkeypatch, tmp_path, repo_ac, code):
    cfg, _ = cfg_specs
    _outbound(cfg, tmp_path, repo_ac=repo_ac)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    assert CliRunner().invoke(cli, ["spec", "verify", "ACME-0001"]).exit_code == 0
    r = CliRunner().invoke(cli, ["spec", "verify", "ACME-0001", "--strict"])
    assert r.exit_code == code, r.output


def test_cli_verify_json_and_strict(cfg_specs, monkeypatch):
    cfg, specs = cfg_specs
    _write_spec(specs, "9006", """## Acceptance criteria
- [ ] open
## Test plan
t
""", status="done")

    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    runner = CliRunner()

    r = runner.invoke(cli, ["spec", "verify", "SPEC-9006", "--json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["schema"] == "nw.spec.verify.v1"
    assert data["ok"] is False

    r2 = runner.invoke(cli, ["spec", "verify", "SPEC-9006", "--strict"])
    assert r2.exit_code == 1


def test_cli_verify_file_audits_that_copy(cfg_specs, monkeypatch, tmp_path):
    """SPEC-0637: the close audit checks the spec in its worktree, not the registered one."""
    cfg, specs = cfg_specs
    body = "## Acceptance criteria\n- [x] a\n## Test plan\nt\n"
    _write_spec(specs, "9007", body, status="done")
    other = tmp_path / "worktree"
    other.mkdir()
    copy = _write_spec(other, "9007", body.replace("[x]", "[ ]"), status="done")
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)

    def run(sid, *extra):
        return CliRunner().invoke(cli, ["spec", "verify", sid, "--strict", *extra])

    assert run("SPEC-9007").exit_code == 0
    r = run("SPEC-9007", "--file", str(copy))
    assert r.exit_code == 1 and "unchecked" in r.output, r.output
    r = run("SPEC-9007", "--file", str(other / "nope.md"))
    assert r.exit_code == 1 and "spec file not found" in r.output
    r = run("SPEC-9008", "--file", str(copy))
    assert r.exit_code == 1 and "not SPEC-9008" in r.output


# ---- children in other repos (SPEC-0819) -------------------------------------------------------

PLAN = "## Test plan\n\nt\n"
LEFT = PLAN + "\n## Split remainders\n\n- Later — the rest\n"


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


def _epic(store, status="done"):
    return store.spec("SPEC-0001", kind="epic", status=status, body=PLAN)


def _far(store, sid, status="done", body=""):
    return store.spec(sid, where=store.board / "docs" / "specs", status=status, body=body,
                      parent="Meta-Tools/SPEC-0001")


def _checks(report):
    return {c["name"]: c for c in report["checks"]}


@pytest.mark.parametrize("status, severity", [("done", "fail"), ("accepted", "warn")])
def test_verify_other_repo_unfinished_child_and_remainder(store, status, severity):
    _epic(store, status)
    _far(store, "SPEC-0002", status="accepted")
    _far(store, "SPEC-0003", body=LEFT)
    report = verify_spec(store.cfg, "SPEC-0001")
    checks = _checks(report)
    assert checks["epic_children"]["status"] == severity
    assert checks["epic_children"]["detail"] == "unfinished children: boardwright/SPEC-0002=accepted"
    assert checks["epic_remainders"]["status"] == severity
    assert "boardwright/SPEC-0003: - Later — the rest" in checks["epic_remainders"]["detail"]
    assert report["ok"] is (severity == "warn")


def test_verify_tally_counts_other_repo_children(store):
    _epic(store)
    store.spec("SPEC-0004", status="done", parent="SPEC-0001")
    _far(store, "SPEC-0002")
    _far(store, "SPEC-0003", status="rejected")
    check = _checks(verify_spec(store.cfg, "SPEC-0001"))["epic_children"]
    assert check == {"name": "epic_children", "status": "pass",
                     "detail": "3 children decided (2 delivered, 1 rejected)"}


@pytest.mark.parametrize("child, want", [("done", ("pass", "1 children decided")),
                                         ("rejected", ("fail", "every child was rejected"))])
def test_verify_epic_with_other_repo_children_only(store, child, want):
    _epic(store)
    _far(store, "SPEC-0002", status=child)
    check = _checks(verify_spec(store.cfg, "SPEC-0001"))["epic_children"]
    assert check["status"] == want[0] and check["detail"].startswith(want[1])


def test_verify_epic_repos_names_what_was_not_read(store, tmp_path):
    path = _epic(store)
    _far(store, "SPEC-0002")
    clean = verify_spec(store.cfg, "SPEC-0001")
    assert clean["ok"] and "epic_repos" not in _checks(clean)

    store.cfg["outbox_targets"]["gone"] = {"repo_path": str(tmp_path / "nowhere")}
    store.cfg["outbox_targets"]["lost"] = {"repo_path": str(tmp_path / "nowhere-else")}
    report = verify_spec(store.cfg, "SPEC-0001")
    assert _checks(report)["epic_repos"] == {
        "name": "epic_repos", "status": "warn", "detail": "could not read: gone, lost"}
    assert report["ok"] is True

    loose = tmp_path / "loose"
    loose.mkdir()
    copy = loose / path.name
    copy.write_text(path.read_text())
    report = V.verify_spec_copy(copy, "SPEC-0001", store.cfg)
    check = _checks(report)["epic_repos"]
    assert check["status"] == "warn" and str(loose) in check["detail"]
    assert "no registered project" in check["detail"]


def test_verify_without_cfg_or_for_a_feature_is_unchanged(store, tmp_path):
    path = _epic(store)
    _far(store, "SPEC-0002", status="accepted")
    checks = _checks(V.verify_spec_file(path, specs_dir=path.parent))
    assert checks["epic_children"]["detail"] == "epic has no parent: children on disk"
    assert "epic_repos" not in checks
    store.cfg["outbox_targets"]["gone"] = {"repo_path": str(tmp_path / "nowhere")}
    feature = store.spec("SPEC-0005", body=PLAN)
    assert "epic_repos" not in _checks(V.verify_spec_file(feature, specs_dir=feature.parent,
                                                          cfg=store.cfg))
    assert "epic_repos" not in _checks(V.verify_spec_file(path, cfg=store.cfg))


def test_verify_from_a_linked_worktree_reads_other_repos(store, tmp_path, monkeypatch):
    _epic(store)
    _far(store, "SPEC-0002", status="accepted")

    def git(*args):
        subprocess.run(["git", "-C", str(store.repo), "-c", "user.email=t@example.com",
                        "-c", "user.name=t", *args], check=True, capture_output=True)

    wt = tmp_path / "wt"
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "c")
    git("worktree", "add", "-q", "-b", "side", str(wt))
    copy = wt / "docs" / "specs" / "0001-s.md"

    in_wt = {**store.cfg, "specs_dir": str(wt / "docs" / "specs")}
    for report in (verify_spec(in_wt, "SPEC-0001"),
                   V.verify_spec_copy(copy, "SPEC-0001", store.cfg)):
        checks = _checks(report)
        assert "boardwright/SPEC-0002" in checks["epic_children"]["detail"]
        assert "epic_repos" not in checks

    monkeypatch.setattr("nightwright.cli.load_config", lambda: store.cfg)
    for extra in ((), ("--file", str(copy))):
        r = CliRunner().invoke(cli, ["spec", "verify", "SPEC-0001", "--json", *extra])
        assert r.exit_code == 0, r.output
        data = json.loads(r.output)
        assert data["path"].endswith("0001-s.md") and data["ok"] is False
        assert "boardwright/SPEC-0002" in _checks(data)["epic_children"]["detail"]


def test_verify_in_another_projects_checkout_reads_other_repos(store, monkeypatch):
    """The foreign-scope path: the epic is boardwright's, its child a Meta-Tools spec."""
    board_specs = store.board / "docs" / "specs"
    epic = store.spec("SPEC-0007", where=board_specs, kind="epic", status="done", body=PLAN)
    store.spec("SPEC-0008", status="accepted", parent="boardwright/SPEC-0007", body=LEFT)
    subprocess.run(["git", "init", "-q", "-b", "main", str(store.board)], check=True,
                   capture_output=True)
    monkeypatch.delenv("NW_CAMPAIGN", raising=False)
    monkeypatch.chdir(store.board)

    report = verify_spec(store.cfg, "SPEC-0007")

    assert report["path"] == str(epic.resolve()) and report["ok"] is False
    checks = _checks(report)
    assert checks["epic_children"]["status"] == "fail"
    assert checks["epic_children"]["detail"] == "unfinished children: Meta-Tools/SPEC-0008=accepted"
    assert checks["epic_remainders"]["status"] == "fail"
    assert "Meta-Tools/SPEC-0008: - Later — the rest" in checks["epic_remainders"]["detail"]
    assert "epic_repos" not in checks
