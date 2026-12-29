"""SPEC-0908: a `.nw/profiles` profile may list the project's declared reviewers. Temp git
projects with `.nw/personas/` and `.nw/profiles/`; the queue campaigns use scripted personas."""
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright.agentic import persona_defs as PD
from nightwright.agentic import personas as PS
from nightwright.agentic import profiles as PR
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.cli import cli
from test_agentic_e2e import (_git, _git_env, added, impl_done, make_cfg, make_repo,  # noqa: F401
                              review, script)
from test_agentic_reviewers import PersonaRunner, drive

pytestmark = pytest.mark.integration

SCHEMA = "schema: nw.profile.v1\n"
BOARD = "board_reviewer"
BUILTINS = "conformance_reviewer, test_reviewer, adversarial_reviewer"


def _declare(directory, name, role="reviewer", extra=""):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.md").write_text("Review {{spec_text}}\n", encoding="utf-8")
    (directory / f"{name}.yaml").write_text(
        f"schema: nw.persona.v1\nname: {name}\nrole: {role}\ntemplate: {name}.md\n{extra}",
        encoding="utf-8")


def _profile(directory, name, text):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.yaml"
    path.write_text(SCHEMA + text, encoding="utf-8")
    return path


@pytest.fixture
def env(tmp_path):
    """cfg, main checkout with a declared `board_reviewer`, its personas and profiles dirs."""
    cfg = {"config_dir": str(tmp_path / "cfg"), "agentic": {"profiles": {}}}
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _declare(root / ".nw" / "personas", BOARD, extra="model: haiku\neffort: low\n")
    (root / ".nw" / "profiles").mkdir()
    return cfg, root, root / ".nw" / "personas", root / ".nw" / "profiles"


def _resolve(cfg, root, name="balanced"):
    return PR.resolve_profile(cfg, name, project_root=root)


def _refusal(cfg, root, name="balanced"):
    with pytest.raises(ValueError) as e:
        _resolve(cfg, root, name)
    return str(e.value)


# ---- resolution and settings (AC1, AC2) -------------------------------------------------------

@pytest.mark.parametrize("reviewers", [["conformance_reviewer", BOARD], [BOARD]])
@pytest.mark.parametrize("entry", [False, True])
def test_project_profile_accepts_a_declared_reviewer(env, reviewers, entry):
    cfg, root, _, profiles = env
    builtin = _resolve(cfg, root)["personas"]
    text = f"reviewers: [{', '.join(reviewers)}]\n"
    if entry:
        text += f"personas: {{{BOARD}: {{effort: high}}}}\n"
    _profile(profiles, "balanced", text)
    prof = _resolve(cfg, root)
    assert prof["reviewers"] == reviewers
    want = dict(builtin, **({BOARD: {"effort": "high"}} if entry else {}))
    assert prof["personas"] == want


def test_profile_entry_overrides_the_definition(env):
    cfg, root, _, profiles = env
    persona = PD.load_registry(root, user_dir=PD.user_personas_dir(cfg))[BOARD]
    _profile(profiles, "balanced", f"reviewers: [{BOARD}]\n")
    plain = PS.declared_settings(_resolve(cfg, root), persona)
    assert (plain["model"], plain["effort"]) == ("haiku", "low")
    _profile(profiles, "balanced",
             f"reviewers: [{BOARD}]\npersonas: {{{BOARD}: {{effort: high}}}}\n")
    over = PS.declared_settings(_resolve(cfg, root), persona)
    assert (over["model"], over["effort"]) == ("haiku", "high")


@pytest.mark.parametrize("settings,needle", [
    ("{effrt: high}", f"personas.{BOARD}.effrt: unknown key"),
    ("{effort: extreme}", f"personas.{BOARD}.effort: must be one of"),
    ("{max_budget_usd: 0}", f"personas.{BOARD}.max_budget_usd: must be a number > 0"),
    ("3", f"personas.{BOARD}: must be a mapping"),
])
def test_bad_setting_of_a_declared_reviewer_is_refused(env, settings, needle):
    cfg, root, _, profiles = env
    _profile(profiles, "balanced", f"reviewers: [{BOARD}]\npersonas: {{{BOARD}: {settings}}}\n")
    assert needle in _refusal(cfg, root)


# ---- the message table (AC3) ------------------------------------------------------------------

def _list(profiles, *names, extra=""):
    _profile(profiles, "balanced", f"reviewers: [{', '.join(names)}]\n{extra}")


@pytest.mark.parametrize("name", ["nobody", "user_reviewer", "other_reviewer"])
def test_unknown_user_declared_and_other_project_reviewers(env, tmp_path, name):
    cfg, root, _, profiles = env
    _declare(Path(cfg["config_dir"]) / "personas", "user_reviewer")
    _declare(tmp_path / "other" / ".nw" / "personas", "other_reviewer")
    _list(profiles, name)
    assert _refusal(cfg, root) == (f"profile 'balanced': unknown reviewer persona '{name}'; "
                                   f"known reviewers: {BUILTINS}, {BOARD}")


@pytest.mark.parametrize("name", ["implementer", "gate_triager", "board_impl", "board_triager"])
def test_non_reviewer_in_reviewers(env, name):
    cfg, root, personas, profiles = env
    _declare(personas, "board_impl", role="implementer")
    _declare(personas, "board_triager", role="triager")
    _list(profiles, name)
    assert _refusal(cfg, root) == f"profile 'balanced': persona '{name}' is not a reviewer persona"


@pytest.mark.parametrize("role", ["reviewer", "implementer"])       # broken wins over the role
def test_broken_declaration_in_reviewers(env, role):
    cfg, root, personas, profiles = env
    _declare(personas, "bad_one", role=role, extra="bogus: 1\n")
    _list(profiles, "bad_one")
    assert _refusal(cfg, root) == (
        "profile 'balanced': reviewer 'bad_one' has a broken declaration: "
        "proj:.nw/personas/bad_one.yaml: bogus: unknown key (see nw personas validate)")


def test_a_name_also_declared_by_the_user_is_broken(env):
    cfg, root, _, profiles = env
    _declare(Path(cfg["config_dir"]) / "personas", BOARD)
    _list(profiles, BOARD)
    msg = _refusal(cfg, root)
    assert f"reviewer '{BOARD}' has a broken declaration:" in msg
    assert "already declared by user:" in msg


def test_listed_twice_and_read_only_false(env):
    cfg, root, _, profiles = env
    _list(profiles, BOARD, BOARD)
    assert _refusal(cfg, root) == f"profile 'balanced': reviewer '{BOARD}' is listed twice"
    _list(profiles, BOARD, extra=f"personas: {{{BOARD}: {{read_only: false}}}}\n")
    assert _refusal(cfg, root) == f"profile 'balanced': reviewer '{BOARD}' must be read_only"


# ---- names under `personas:` (AC3) ------------------------------------------------------------

@pytest.mark.parametrize("name,problem", [
    ("nobody", "unknown persona; known: "),
    ("user_reviewer", "unknown persona; known: "),
    ("board_impl", "not a reviewer persona"),
    ("bad_one", "broken declaration: proj:.nw/personas/bad_one.yaml: bogus: unknown key "
                "(see nw personas validate)"),
])
def test_bad_name_under_personas(env, name, problem):
    cfg, root, personas, profiles = env
    _declare(Path(cfg["config_dir"]) / "personas", "user_reviewer")
    _declare(personas, "board_impl", role="implementer")
    _declare(personas, "bad_one", extra="bogus: 1\n")
    path = _profile(profiles, "balanced", f"personas: {{{name}: {{effort: high}}}}\n")
    msg = _refusal(cfg, root)
    assert msg.startswith(f"profile 'balanced': {path}: personas.{name}: {problem}")
    if problem.startswith("unknown"):
        known = msg.split("known: ")[1].split(", ")
        assert known == sorted([*PS.PERSONAS, BOARD])


def test_bad_name_under_personas_names_the_extended_file(env):
    cfg, root, _, profiles = env
    base = _profile(profiles, "base", "extends: balanced\npersonas: {nobody: {effort: high}}\n")
    _profile(profiles, "mine", "extends: base\nslots: 2\n")
    assert _refusal(cfg, root, "mine").startswith(
        f"profile 'mine': {base}: personas.nobody: unknown persona")


# ---- refused layers and roots (AC3, AC4) ------------------------------------------------------

def _outside(profile):
    return (f"profile '{profile}': reviewer '{BOARD}' is declared by the project; only a "
            "profile in its .nw/profiles may list it")


@pytest.mark.parametrize("layer", ["user", "config"])
def test_list_set_outside_the_project_layer(env, layer):
    cfg, root, _, profiles = env
    if layer == "user":
        _profile(Path(cfg["config_dir"]) / "profiles", "balanced", f"reviewers: [{BOARD}]\n")
    else:
        cfg["agentic"]["profiles"]["balanced"] = {"reviewers": [BOARD]}
    assert _refusal(cfg, root) == _outside("balanced")
    _profile(profiles, "balanced", "slots: 2\n")          # a project file that keeps the list
    assert _refusal(cfg, root) == _outside("balanced")
    _list(profiles, BOARD)                                # ... one that sets it is accepted
    assert _resolve(cfg, root)["reviewers"] == [BOARD]


def test_personas_entry_outside_the_project_layer_is_refused(env):
    cfg, root, _, _ = env
    cfg["agentic"]["profiles"]["balanced"] = {"personas": {BOARD: {"effort": "high"}}}
    assert f"config.yaml:agentic.profiles.balanced: personas.{BOARD}: unknown persona" \
        in _refusal(cfg, root)
    del cfg["agentic"]["profiles"]["balanced"]
    path = _profile(Path(cfg["config_dir"]) / "profiles", "balanced",
                    f"personas: {{{BOARD}: {{effort: high}}}}\n")
    assert f"{path}: personas.{BOARD}: unknown persona" in _refusal(cfg, root)


@pytest.mark.parametrize("layer", ["user", "config"])
def test_no_project_root_refuses_a_declared_name(env, layer):
    cfg, _, _, _ = env
    if layer == "user":
        _profile(Path(cfg["config_dir"]) / "profiles", "balanced", f"reviewers: [{BOARD}]\n")
    else:
        cfg["agentic"]["profiles"]["balanced"] = {"reviewers": [BOARD]}
    with pytest.raises(ValueError) as e:
        PR.resolve_profile(cfg, "balanced")
    assert str(e.value) == (f"profile 'balanced': unknown reviewer persona '{BOARD}'; "
                            f"known reviewers: {BUILTINS}")


# ---- the queue's review set (AC5) -------------------------------------------------------------

@pytest.mark.parametrize("listed,runs", [
    (["conformance_reviewer", BOARD], ["conformance_reviewer"]),
    ([BOARD, "test_reviewer", "other_board", "conformance_reviewer"],
     ["test_reviewer", "conformance_reviewer"]),
    ([BOARD], ["conformance_reviewer"]),
    ([BOARD, "other_board"], ["conformance_reviewer"]),
])
def test_reviewers_of_leaves_declared_reviewers_out(listed, runs):
    assert PR.reviewers_of({"reviewers": listed}) == runs


# ---- queue.tick (AC6) -------------------------------------------------------------------------

def _queue_env(tmp_path, monkeypatch, listed):
    repo = make_repo(tmp_path)
    _declare(repo / ".nw" / "personas", BOARD)
    _profile(repo / ".nw" / "profiles", "balanced", f"reviewers: [{', '.join(listed)}]\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "declare a reviewer")
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    return cfg, added(cfg, monkeypatch), repo


@pytest.mark.parametrize("listed", [["conformance_reviewer", BOARD], [BOARD]])
def test_campaign_runs_only_the_builtin_reviewers(tmp_path, monkeypatch, listed):
    cfg, cid, _ = _queue_env(tmp_path, monkeypatch, listed)
    runner = PersonaRunner({"implementer": [impl_done()], "conformance_reviewer": [review()]})
    drive(cfg, runner)
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st
    assert runner.calls == ["implementer", "conformance_reviewer"]
    starts = [e["persona"] for e in S.read_ledger(cfg, cid, types=["run.start"])]
    assert starts == ["implementer", "conformance_reviewer"]
    reasons = [e["reason"] for e in S.read_ledger(cfg, cid, types=["transition"])]
    assert "config_invalid" not in reasons


def test_broken_or_removed_listed_declaration_parks_and_resumes(tmp_path, monkeypatch):
    cfg, cid, repo = _queue_env(tmp_path, monkeypatch, ["conformance_reviewer", BOARD])
    runner = PersonaRunner({"implementer": [impl_done()], "conformance_reviewer": [review()]})
    Q.tick(cfg, runner=runner)                                   # admit + open
    st = S.read_state(cfg, cid)
    assert st["state"] == "IMPLEMENTING" and runner.calls == []
    # the worktree keeps its valid copy throughout: it must not stand in for the main checkout's
    copy = Path(st["repo"]["worktree"]) / ".nw" / "personas" / f"{BOARD}.yaml"
    decl = repo / ".nw" / "personas" / f"{BOARD}.yaml"
    good = decl.read_text()

    def events(kind, key):
        return [e[key] for e in S.read_ledger(cfg, cid, types=[kind])]

    def breaks(change, detail):
        change()
        before = list(runner.calls)
        for _ in range(2):
            Q.tick(cfg, runner=runner)
            st = S.read_state(cfg, cid)
            assert st["state"] == "PARKED" and st["park"]["reason"] == "config_invalid", st
            assert st["park"]["detail"].startswith("profile: profile 'balanced': ")
            assert detail in st["park"]["detail"]
        assert runner.calls == before
        assert copy.read_text() == good

    breaks(lambda: decl.write_text(good + "bogus: 1\n"),
           f"reviewer '{BOARD}' has a broken declaration:")
    assert events("run.start", "persona") == []
    decl.write_text(good)
    Q.tick(cfg, runner=runner)
    st = S.read_state(cfg, cid)
    assert st["park"] is None and st["state"] != "PARKED"
    assert events("transition", "reason").count("config_recovered") == 1
    breaks(decl.unlink, f"unknown reviewer persona '{BOARD}'")
    decl.write_text(good)
    drive(cfg, runner)
    assert S.read_state(cfg, cid)["state"] == "MERGED"
    assert events("transition", "reason").count("config_recovered") == 2
    assert runner.calls == ["implementer", "conformance_reviewer"]


# ---- nw profiles (AC7) ------------------------------------------------------------------------

@pytest.fixture
def cli_env(env, monkeypatch):
    cfg, root, _, profiles = env
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.setattr("nightwright.console.console._width", 400)
    monkeypatch.setattr("nightwright.agentic.project.project_root", lambda c, name: root)
    monkeypatch.setattr("nightwright.agentic.project.find_project_for_cwd", lambda c, cwd=None: None)

    def run(*args):
        r = CliRunner().invoke(cli, ["profiles", *args, "--project", "Proj"])
        assert r.exit_code == 0, r.output
        return r.output

    return run, profiles


def test_check_reports_the_reviewers_not_run(cli_env):
    run, profiles = cli_env
    _declare(profiles.parent / "personas", "second_board")
    _list(profiles, "test_reviewer", BOARD, "second_board")
    _profile(profiles, "only", f"extends: frugal\nreviewers: [{BOARD}]\n")
    lines = run("check").splitlines()
    note = "  declared reviewers not run yet (Pipeline A3): "
    assert lines[lines.index("✓ balanced") + 1] == \
        f"{note}{BOARD}, second_board; the queue runs test_reviewer"
    assert lines[lines.index("✓ only") + 1] == \
        f"{note}{BOARD}; the queue runs conformance_reviewer"
    assert sum(line.startswith(note) for line in lines) == 2
    rows = {r["name"]: r for r in json.loads(run("check", "--json"))["results"]}
    assert rows["balanced"]["not_run"] == [BOARD, "second_board"]
    assert rows["only"]["not_run"] == [BOARD]
    assert set(rows["frugal"]) == {"name", "ok", "error"}
    listed = {p["name"]: p for p in json.loads(run("list", "--json"))["profiles"]}
    assert listed["balanced"]["ok"] and \
        listed["balanced"]["reviewers"] == ["test_reviewer", BOARD, "second_board"]


def test_check_output_without_declared_reviewers_is_unchanged(cli_env):
    run, _ = cli_env
    lines = run("check").splitlines()
    assert lines[1:] == ["✓ balanced", "✓ frugal", "✓ thorough"]
    results = json.loads(run("check", "--json"))["results"]
    assert [set(r) for r in results] == [{"name", "ok", "error"}] * 3


# ---- cost of the scan, and the docs (AC8) -----------------------------------------------------

def test_declarations_are_read_only_when_a_profile_names_one(env, monkeypatch):
    cfg, root, _, profiles = env
    scans = []
    real = PD.scan
    monkeypatch.setattr(PD, "scan", lambda *a, **kw: scans.append(a) or real(*a, **kw))
    _resolve(cfg, root)
    assert scans == []
    _list(profiles, BOARD)
    _resolve(cfg, root)
    assert len(scans) == 1


def test_docs_say_a_project_profile_may_list_declared_reviewers():
    doc = Path(__file__).resolve().parent.parent / "docs/product/loop/persona-runs.md"
    text = " ".join(doc.read_text(encoding="utf-8").split())
    assert "`.nw/profiles/` may name that project's declared reviewers in `reviewers:`" in text
    assert "but the queue does not run it yet" in text
    assert "Profiles cannot name them" not in text
