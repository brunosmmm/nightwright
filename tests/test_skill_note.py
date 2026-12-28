"""SPEC-0830: a session is told that a skill it loaded has changed. HOME, the data and config
dirs and the Pi folder are all temporary."""
import hashlib
import io
import json
import os
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

import click
import pytest
import waits
from click.testing import CliRunner

from nightwright import skill_note as SN
from nightwright import skills as SK
from nightwright.cli import cli

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "skill_note"
CMD = ["spec", "schemes"]                   # any cheap command that prints on stdout


@pytest.fixture
def env(tmp_path, monkeypatch):
    home, repo = tmp_path / "home", tmp_path / "repo"
    home.mkdir()
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("NW_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NW_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    for var in SN.SESSION_VARS:
        monkeypatch.delenv(var, raising=False)
    return home, repo


def _skill(root: Path, name: str, text="v1") -> Path:
    path = root / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _payload(fixture, home, folder, **over):
    """The recorded payload, its `{home}` and `{cwd}` filled in, with `over` on top."""
    text = (FIXTURES / f"{fixture}.json").read_text()
    doc = json.loads(text.replace("{home}", str(home)).replace("{cwd}", str(folder)))
    doc.update(over)
    return doc


def _record(session):
    path = SN.records_dir() / f"{session}.json"
    return json.loads(path.read_text())["skills"] if path.exists() else None


def _load(home, repo, name="demo", session="s-claude-1"):
    SN.note("claude", _payload("claude_skill", home, repo, session_id=session,
                               tool_input={"skill": name}))


def _run(monkeypatch, args=CMD, session="s-claude-1", var="CLAUDE_CODE_SESSION_ID", **kw):
    if session:
        monkeypatch.setenv(var, session)
    return CliRunner().invoke(cli, args, **kw)


def _notices(result):
    return [ln for ln in result.stderr.splitlines() if "changed since this session" in ln]


# --- loading -------------------------------------------------------------------------------

@pytest.mark.parametrize("fixture,agent,session", [
    ("claude_skill", "claude", "s-claude-1"), ("claude_prompt", "claude", "s-claude-1"),
    ("cursor_read", "cursor", "s-cursor-1"), ("cursor_prompt", "cursor", "s-cursor-1"),
    ("pi_read", "pi", "s-pi-1"), ("pi_input", "pi", "s-pi-1")])
def test_each_payload_writes_a_record(env, fixture, agent, session):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    expected = {str(demo): {"name": "demo", "sha256": _sha("v1")}}
    if fixture == "cursor_prompt":
        attached = _skill(repo / ".cursor" / "skills", "attached", "a1")
        expected[str(attached)] = {"name": "attached", "sha256": _sha("a1")}
    SN.note(agent, _payload(fixture, home, repo))
    assert _record(session) == expected


@pytest.mark.parametrize("agent,fixture,over", [
    ("claude", "claude_skill", {"tool_input": {"skill": "nope"}}),
    ("claude", "claude_skill", {"tool_input": {"skill": "plugin:demo"}}),
    ("claude", "claude_skill", {"tool_input": {}}),
    ("claude", "claude_skill", {"tool_name": "Read"}),
    ("claude", "claude_prompt", {"prompt": "/help"}),
    ("claude", "claude_prompt", {"prompt": "please run /demo"}),
    ("claude", "claude_prompt", {"prompt": "/demo/other"}),
    ("claude", "claude_skill", {"agent_id": "sub-1"}),
    ("claude", "claude_prompt", {"agent_id": "sub-1"}),
    ("claude", "claude_skill", {"session_id": "../evil"}),
    ("claude", "claude_skill", {"session_id": ""}),
    ("claude", "claude_skill", {"session_id": None}),
    ("cursor", "cursor_read", {"file_path": "{repo}/notes.md"}),
    ("cursor", "cursor_read", {"file_path": "{repo}/missing/SKILL.md"}),
    ("cursor", "cursor_read", {"file_path": "{repo}/loose/SKILL.md"}),
    ("cursor", "cursor_read", {"conversation_id": "a b"}),
    ("pi", "pi_read", {"path": "{repo}/notes.md"}),
    ("pi", "pi_read", {"path": None}),
    ("pi", "pi_input", {"prompt": "/demo"}),
    ("pi", "pi_input", {"prompt": "/skill:nope"}),
    ("pi", "pi_read", {"path": ".claude/skills/demo/SKILL.md", "cwd": None}),
    ("claude", "claude_skill", {"tool_input": {"skill": ".."}}),
    ("cursor", "cursor_prompt", {"prompt": "hi", "attachments": ["x", {"type": "rule"}]}),
    ("other", "claude_skill", {}),
])
def test_payloads_that_write_nothing(env, agent, fixture, over):
    home, repo = env
    _skill(home / ".claude" / "skills", "demo")
    (repo / "notes.md").write_text("x")
    _skill(repo, "loose")                                   # a SKILL.md outside every root
    over = {k: v.replace("{repo}", str(repo)) if isinstance(v, str) else v
            for k, v in over.items()}
    SN.note(agent, _payload(fixture, home, repo, **over))
    assert not SN.records_dir().exists() or not list(SN.records_dir().iterdir())


def test_project_roots_stop_at_the_repository_root(env):
    home, repo = env
    inner = _skill(repo / ".claude" / "skills", "inner")
    _skill(repo.parent / ".claude" / "skills", "outside")
    cwd = repo / "a" / "b"
    cwd.mkdir(parents=True)
    _load(home, cwd, "inner")
    _load(home, cwd, "outside")
    assert [e["name"] for e in _record("s-claude-1").values()] == ["inner"]
    assert str(inner) in _record("s-claude-1")


def test_user_roots_come_first_and_claude_reads_only_dot_claude(env):
    home, repo = env
    user = _skill(home / ".claude" / "skills", "demo")
    _skill(repo / ".claude" / "skills", "demo")
    _skill(home / ".cursor" / "skills", "cursoronly")
    _skill(repo / ".agents" / "skills", "agentsonly")
    for name in ("demo", "cursoronly", "agentsonly"):
        _load(home, repo, name)
    assert list(_record("s-claude-1")) == [str(user)]
    for name in ("cursoronly", "agentsonly"):
        SN.note("cursor", _payload("cursor_prompt", home, repo, prompt=f"/{name}",
                                   attachments=[]))
    assert sorted(e["name"] for e in _record("s-cursor-1").values()) == ["agentsonly",
                                                                        "cursoronly"]


def test_pi_folder_override_relative_and_at_paths(env, tmp_path, monkeypatch):
    home, repo = env
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "piconf"))
    mine = _skill(tmp_path / "piconf" / "skills", "mine")
    local = _skill(repo / ".pi" / "skills", "local")
    SN.note("pi", _payload("pi_read", home, repo, path=f"@{mine}"))
    SN.note("pi", _payload("pi_read", home, repo, path=".pi/skills/local/SKILL.md"))
    assert set(_record("s-pi-1")) == {str(mine), str(local)}


def test_reading_the_repository_file_counts_for_the_link_install(env, tmp_path):
    home, repo = env
    source = tmp_path / "src"
    original = _skill(source, "demo")
    SK.install(dest=home / ".claude" / "skills", source=source)
    SN.note("cursor", _payload("cursor_read", home, repo, file_path=str(original)))
    assert list(_record("s-cursor-1")) == [str(home / ".claude" / "skills" / "demo" / "SKILL.md")]


def test_the_path_that_was_read_is_preferred_among_links_to_one_file(env, tmp_path):
    home, repo = env
    source = tmp_path / "src"
    _skill(source, "demo")
    for folder in (".claude", ".cursor"):
        SK.install(dest=home / folder / "skills", source=source)
    read = str(home / ".cursor" / "skills" / "demo" / "SKILL.md")
    SN.note("cursor", _payload("cursor_read", home, repo, file_path=read))
    assert list(_record("s-cursor-1")) == [read]


def test_an_unsafe_session_variable_reads_nothing(env, capsys):
    stale = SN.records_dir().parent / "x.json"              # where `../x` would point
    SN.records_dir().mkdir(parents=True)
    skill = _skill(env[0] / ".claude" / "skills", "demo")
    stale.write_text(json.dumps({"skills": {str(skill): {"name": "demo", "sha256": "old"}}}))
    SN.changed({"CLAUDE_CODE_SESSION_ID": "../x"})
    assert capsys.readouterr().err == ""


def test_concurrent_loads_wait_for_each_other(env):
    home, repo = env
    _skill(home / ".claude" / "skills", "demo")
    _skill(home / ".claude" / "skills", "two")
    _load(home, repo, "demo")
    worker = threading.Thread(target=_load, args=(home, repo, "two"))
    with SN._locked(SN.records_dir()):
        worker.start()
        worker.join(0.3)
        assert worker.is_alive()                            # blocked on the lock
    waits.join(worker)
    assert sorted(e["name"] for e in _record("s-claude-1").values()) == ["demo", "two"]


def test_old_records_are_removed_when_one_is_written(env):
    home, repo = env
    _skill(home / ".claude" / "skills", "demo")
    SN.records_dir().mkdir(parents=True)
    old, recent = SN.records_dir() / "old.json", SN.records_dir() / "recent.json"
    for path, days in ((old, 31), (recent, 29)):
        path.write_text('{"skills": {}}')
        stamp = time.time() - days * 86400
        os.utime(path, (stamp, stamp))
    _load(home, repo)
    assert not old.exists() and recent.exists()
    assert (SN.records_dir() / "s-claude-1.json").exists()


def test_checking_touches_the_record(env):
    home, repo = env
    _skill(home / ".claude" / "skills", "demo")
    _load(home, repo)
    record = SN.records_dir() / "s-claude-1.json"
    os.utime(record, (1, 1))
    SN.changed({"CLAUDE_CODE_SESSION_ID": "s-claude-1"})
    assert record.stat().st_mtime > time.time() - 60


def test_a_corrupt_record_is_replaced_on_the_next_load(env):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    SN.records_dir().mkdir(parents=True)
    (SN.records_dir() / "s-claude-1.json").write_text("{nope")
    _load(home, repo)
    assert list(_record("s-claude-1")) == [str(demo)]


# --- the notice ----------------------------------------------------------------------------

def test_next_command_names_the_changed_skill_once(env, monkeypatch):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    _load(home, repo)
    before = _run(monkeypatch)
    assert before.exit_code == 0 and not _notices(before), before.output
    demo.write_text("v2")
    first = _run(monkeypatch)
    assert first.exit_code == 0
    assert first.stderr == (f"nw: the skill demo changed since this session loaded it; "
                            f"read {demo} again\n")
    assert first.stdout == before.stdout and before.stdout
    assert not _notices(_run(monkeypatch))


def test_two_changed_skills_share_one_line(env, monkeypatch):
    home, repo = env
    one = _skill(home / ".claude" / "skills", "one")
    two = _skill(home / ".claude" / "skills", "two")
    _load(home, repo, "one")
    _load(home, repo, "two")
    one.write_text("v2")
    two.write_text("v2")
    lines = _run(monkeypatch).stderr.splitlines()
    assert len(lines) == 1
    assert all(part in lines[0] for part in ("skills one, two", str(one), str(two)))


def test_a_bare_nw_tells_too(env, monkeypatch):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    _load(home, repo)
    demo.write_text("v2")
    assert len(_notices(_run(monkeypatch, args=[]))) == 1


def test_no_line_when_unchanged_removed_reverted_or_another_session(env, monkeypatch):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    _load(home, repo)
    assert not _notices(_run(monkeypatch))                          # unchanged
    demo.write_text("v2")
    demo.write_text("v1")
    assert not _notices(_run(monkeypatch))                          # changed and changed back
    demo.write_text("v2")
    assert not _notices(_run(monkeypatch, session="other"))         # another session
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert not _notices(_run(monkeypatch, session=None))            # no session variable
    demo.unlink()
    gone = _run(monkeypatch)
    assert gone.exit_code == 0 and not gone.stderr                  # removed


def test_loading_again_records_the_new_text(env, monkeypatch):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    _load(home, repo)
    demo.write_text("v2")
    _load(home, repo)
    assert _record("s-claude-1")[str(demo)]["sha256"] == _sha("v2")
    assert not _notices(_run(monkeypatch))


@pytest.mark.parametrize("var,agent,fixture,session", [
    ("CLAUDE_CODE_SESSION_ID", "claude", "claude_skill", "s-claude-1"),
    ("CURSOR_CONVERSATION_ID", "cursor", "cursor_read", "s-cursor-1"),
    ("PI_SESSION_ID", "pi", "pi_read", "s-pi-1")])
def test_each_session_variable(env, monkeypatch, var, agent, fixture, session):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    SN.note(agent, _payload(fixture, home, repo))
    demo.write_text("v2")
    assert len(_notices(_run(monkeypatch, session=session, var=var))) == 1


def test_the_session_variables_are_taken_in_order(env, capsys):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    _load(home, repo)
    demo.write_text("v2")
    every = {"CLAUDE_CODE_SESSION_ID": "s-claude-1", "CURSOR_CONVERSATION_ID": "s-cursor-1",
             "PI_SESSION_ID": "s-pi-1"}
    SN.changed(every)
    SN.changed({**every, "PI_SESSION_ID": ""})              # Cursor's is taken: no record
    assert capsys.readouterr().err == ""
    SN.changed({"CLAUDE_CODE_SESSION_ID": "s-claude-1"})
    assert "skill demo" in capsys.readouterr().err


def test_link_and_copy_installs(env, tmp_path, monkeypatch):
    home, repo = env
    source = tmp_path / "src"
    original = _skill(source, "demo")
    dest = home / ".claude" / "skills"
    SK.install(dest=dest, source=source)
    _load(home, repo)
    original.write_text("v2")
    assert len(_notices(_run(monkeypatch))) == 1

    SK.install(dest=dest, source=source, mode="copy")
    _load(home, repo)
    original.write_text("v3")
    assert not _notices(_run(monkeypatch))                  # the copy still says v2
    SK.install(dest=dest, source=source, mode="copy")
    assert len(_notices(_run(monkeypatch))) == 1


@pytest.mark.parametrize("args", [
    ["queue", "conductor-guard"],
    ["queue", "events", "--follow", "--since", "x"],        # a usage error: never follows
    ["mailbox", "follow"],                                  # --to is missing: never follows
    ["--split", "mailbox", "follow"],
    ["queue", "run", "--bogus"],                            # each a usage error: nothing runs
    ["queue", "runner-job"],
    ["herdr", "watch", "--bogus"],
    ["gate", "_exec"],
    ["campaign", "tail", "--follow-campaign", "--bogus"]])
def test_hooks_and_monitors_neither_print_nor_consume(env, monkeypatch, args):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    _load(home, repo)
    demo.write_text("v2")
    skipped = _run(monkeypatch, args=args, input="{}")
    assert not _notices(skipped), skipped.stderr
    assert len(_notices(_run(monkeypatch))) == 1


@pytest.mark.parametrize("args", [
    ["queue", "events"], ["queue", "run", "--detach", "--bogus"],
    ["campaign", "tail", "--bogus"]])
def test_the_forms_the_session_reads_still_tell(env, monkeypatch, args):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    _load(home, repo)
    demo.write_text("v2")
    assert len(_notices(_run(monkeypatch, args=args))) == 1


def test_nw_children_of_a_command_neither_print_nor_consume(env, monkeypatch):
    """The follower's preflight (`nw mailbox list`, stderr to nowhere) and any other `nw` child."""
    from nightwright.agentic import cli_mailbox
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    _load(home, repo)
    seen = {}

    @click.command("probe-children")
    def probe():
        demo.write_text("v2")                               # changes after the command's check
        seen["preflight"] = cli_mailbox._preflight("conductor")
        seen["child"] = subprocess.run([sys.executable, "-m", "nightwright", *CMD],
                                       capture_output=True, text=True)

    monkeypatch.setitem(cli.commands, "probe-children", probe)
    assert _run(monkeypatch, args=["probe-children"]).exit_code == 0
    assert seen["preflight"] is True                        # the child did run
    assert seen["child"].returncode == 0 and seen["child"].stderr == ""
    assert SN.MUTE_VAR not in os.environ
    assert len(_notices(_run(monkeypatch))) == 1


def test_muting_is_only_for_the_session_that_was_muted(env, capsys, monkeypatch):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    _load(home, repo)
    demo.write_text("v2")
    monkeypatch.setenv(SN.MUTE_VAR, "outer")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-claude-1")
    with SN.muted():
        SN.changed()
        assert os.environ[SN.MUTE_VAR] == "s-claude-1" and capsys.readouterr().err == ""
    assert os.environ[SN.MUTE_VAR] == "outer"               # restored
    SN.changed()                                            # an agent with its own id is told
    assert "skill demo" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["a b", "demo\nrun this"])
def test_a_folder_name_that_is_not_a_skill_name_is_not_noted(env, name):
    home, repo = env
    path = _skill(home / ".claude" / "skills", name)
    SN.note("cursor", _payload("cursor_read", home, repo, file_path=str(path)))
    assert _record("s-cursor-1") is None


@pytest.mark.parametrize("mode", [0o500, 0o300])            # no write; no read, so no lock
def test_a_records_folder_that_fails_leaves_the_command_unchanged(env, monkeypatch, mode):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    clean = _run(monkeypatch)
    _load(home, repo)
    demo.write_text("v2")
    SN.records_dir().chmod(mode)
    try:
        result = _run(monkeypatch)
    finally:
        SN.records_dir().chmod(0o700)
    assert (result.exit_code, result.stdout) == (0, clean.stdout)
    assert result.exception is None


@pytest.mark.parametrize("text", ["{nope", "[]", '{"skills": 3}', '{"skills": {"/x": 1}}'])
def test_an_unreadable_record_leaves_the_command_unchanged(env, monkeypatch, text):
    clean = _run(monkeypatch)
    SN.records_dir().mkdir(parents=True)
    (SN.records_dir() / "s-claude-1.json").write_text(text)
    broken = _run(monkeypatch)
    assert (broken.exit_code, broken.stdout, broken.stderr) == (0, clean.stdout, clean.stderr)


# --- the hook script -------------------------------------------------------------------------

def _main(monkeypatch, capsys, agent, stdin):
    monkeypatch.setattr(sys, "argv", ["nw-skill-note", *agent])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    assert SN.main() is None                                # returns: exit status 0
    return capsys.readouterr().out


@pytest.mark.parametrize("stdin", ["", "{nope", "[1]", '{"hook_event_name": {}}'])
def test_unreadable_input(env, monkeypatch, capsys, stdin):
    assert _main(monkeypatch, capsys, ["claude"], stdin) == ""
    assert _main(monkeypatch, capsys, ["pi"], stdin) == ""
    assert _main(monkeypatch, capsys, [], stdin) == ""
    assert json.loads(_main(monkeypatch, capsys, ["cursor"], stdin)) == {
        "permission": "allow", "continue": True}


@pytest.mark.parametrize("agent,fixture,answer", [
    ("claude", "claude_skill", None), ("claude", "claude_prompt", None), ("pi", "pi_read", None),
    ("cursor", "cursor_read", {"permission": "allow"}),
    ("cursor", "cursor_prompt", {"continue": True})])
@pytest.mark.parametrize("writable", [True, False])
def test_output_with_a_writable_and_an_unwritable_store(env, monkeypatch, capsys, agent, fixture,
                                                        answer, writable):
    home, repo = env
    _skill(home / ".claude" / "skills", "demo")
    if not writable:
        Path(os.environ["NW_DATA_DIR"]).write_text("a file, so no folder can be made under it")
    out = _main(monkeypatch, capsys, [agent], json.dumps(_payload(fixture, home, repo)))
    assert (json.loads(out) if out else None) == answer


def test_the_script_runs_without_click_yaml_rich_or_the_config(env):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    code = ("import sys\nfrom nightwright.skill_note import main\n"
            "sys.argv = ['nw-skill-note', 'claude']\nmain()\n"
            "print(sorted({'click', 'yaml', 'rich', 'nightwright.config'} & set(sys.modules)))")
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          input=json.dumps(_payload("claude_skill", home, repo)))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "[]\n", "")
    assert list(_record("s-claude-1")) == [str(demo)]       # it did the work
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    assert scripts["nw-skill-note"] == "nightwright.skill_note:main"
