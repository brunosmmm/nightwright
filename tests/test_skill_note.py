"""SPEC-0830, SPEC-0839, SPEC-0841: a session is told that a skill it loaded has changed, also a
plugin skill or one of a Pi package. HOME, the data and config dirs, the Pi folder and the temporary folders are all temporary."""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid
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
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_PID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_PLUGIN_DIRS", raising=False)
    monkeypatch.setenv("TMPDIR", str(home / "tmp"))             # no real session folder is read
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(home / "cctmp"))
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


# --- plugin and synced skills (SPEC-0839) ----------------------------------------------------

def _write_json(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc))
    return path


def _installed_file(home):
    return home / ".claude" / "plugins" / "installed_plugins.json"


def _plugin(home, plugin="kit", market="mkt", version="1.0.0", skills=("demo",), text="v1",
            project=None, keep=False):
    """An installed Claude Code plugin in its version folder. The install replaces the earlier
    ones of the same plugin, as an update does; with `keep` it is added to them."""
    root = home / ".claude" / "plugins" / "cache" / market / plugin / version
    root.mkdir(parents=True, exist_ok=True)
    for skill in skills:
        _skill(root / "skills", skill, text)
    path = _installed_file(home)
    doc = json.loads(path.read_text()) if path.exists() else {"version": 2, "plugins": {}}
    entry = {"scope": "project" if project else "user", "installPath": str(root)}
    if project:
        entry["projectPath"] = str(project)
    key = f"{plugin}@{market}"
    doc["plugins"][key] = (doc["plugins"].get(key, []) if keep else []) + [entry]
    _write_json(path, doc)
    return root


def _cursor_plugin(home, plugin="kit", market="pub", revision="r1", skills=("demo",), text="v1",
                   at=1000, complete=True):
    root = home / ".cursor" / "plugins" / "cache" / market / plugin / revision
    root.mkdir(parents=True, exist_ok=True)
    for skill in skills:
        _skill(root / "skills", skill, text)
    if complete:
        (root / ".cache-complete").write_text("")
        os.utime(root / ".cache-complete", (at, at))
    return root


def _synced_skill(home, bucket="acct", skill="docs", text="v1", at=1000):
    folder = home / ".claude" / "skills" / "synced" / bucket
    path = _skill(folder, skill, text)
    manifest = _write_json(folder / "manifest.json", {})
    os.utime(manifest, (at, at))
    return path


def _claude_entry(path, name="kit:demo", ident="kit@mkt", project="", text="v1"):
    return {str(path): {"name": name, "sha256": _sha(text),
                        "plugin": {"source": "claude", "id": ident, "project": project}}}


def _cursor_entry(path, name="kit:demo", ident="pub/kit", text="v1"):
    return {str(path): {"name": name, "sha256": _sha(text),
                        "plugin": {"source": "cursor", "id": ident, "project": ""}}}


def _cursor_say(home, repo, prompt):
    SN.note("cursor", _payload("cursor_prompt", home, repo, prompt=prompt, attachments=[]))


def _cursor_read(home, repo, path):
    SN.note("cursor", _payload("cursor_read", home, repo, file_path=str(path)))


def _forget():
    for path in SN.records_dir().glob("*.json"):
        path.unlink()


@pytest.mark.parametrize("fixture,over", [
    ("claude_skill", {"tool_input": {"skill": "kit:demo"}}),
    ("claude_prompt", {"prompt": "/kit:demo do the thing"})])
def test_a_plugin_skill_load_is_recorded(env, fixture, over):
    home, repo = env
    root = _plugin(home)
    SN.note("claude", _payload(fixture, home, repo, **over))
    assert _record("s-claude-1") == _claude_entry(root / "skills" / "demo" / "SKILL.md")


@pytest.mark.parametrize("where", ["plugin.json", "marketplace.json"])
@pytest.mark.parametrize("form", ["one skill", "a list", "a folder of skills"])
def test_declared_skills_are_found(env, where, form):
    home, repo = env
    root = _plugin(home, skills=())
    path = _skill(root / "extra", "tool")
    declared = {"one skill": "./extra/tool", "a list": [7, "./extra/tool"],
                "a folder of skills": "./extra"}[form]
    if where == "plugin.json":
        _write_json(root / ".claude-plugin" / "plugin.json", {"skills": declared})
    else:
        market = home / "markets" / "mkt"
        _write_json(home / ".claude" / "plugins" / "known_marketplaces.json",
                    {"mkt": {"installLocation": str(market)}})
        _write_json(market / ".claude-plugin" / "marketplace.json",
                    {"plugins": ["x", {"name": "other", "skills": "./nope"},
                                 {"name": "kit", "skills": declared}]})
    _load(home, repo, "kit:tool")
    assert _record("s-claude-1") == _claude_entry(path, name="kit:tool")


@pytest.mark.parametrize("front,name", [
    ('---\nname: "renamed"\n---\nbody', "renamed"),
    ("---\nname: a b\n---\n", "tool"),                      # unsafe: the folder's name
    ("---\ndescription: d\n---\nname: late\n", "tool"),     # after the front matter
    ("name: bare\n", "tool")])
def test_a_declared_single_skill_is_named_by_its_front_matter(env, front, name):
    home, repo = env
    root = _plugin(home, skills=())
    path = _skill(root / "extra", "tool", front)
    _write_json(root / ".claude-plugin" / "plugin.json", {"skills": "./extra/tool"})
    _load(home, repo, f"kit:{name}")
    assert _record("s-claude-1") == _claude_entry(path, name=f"kit:{name}", text=front)


def test_a_project_install_is_used_only_inside_its_project_and_wins(env, tmp_path):
    home, repo = env
    project = tmp_path / "proj"
    (project / "sub").mkdir(parents=True)
    scoped = _plugin(home, version="2.0.0", project=project, text="p")
    _load(home, repo, "kit:demo")                           # outside it, and no user install
    assert _record("s-claude-1") is None
    user = _plugin(home, keep=True, text="u")
    _load(home, repo, "kit:demo")
    assert list(_record("s-claude-1")) == [str(user / "skills" / "demo" / "SKILL.md")]
    _load(home, project / "sub", "kit:demo")
    path = scoped / "skills" / "demo" / "SKILL.md"
    assert _record("s-claude-1") == _claude_entry(path, project=str(project), text="p")


def test_a_project_install_is_looked_up_again_for_its_project(env, monkeypatch):
    home, repo = env
    _plugin(home, project=repo)
    _load(home, repo, "kit:demo")
    _plugin(home, keep=False, version="9.0.0", text="user")             # only a user install
    assert not _notices(_run(monkeypatch))
    new = _plugin(home, version="2.0.0", project=repo, text="v2", keep=True)
    assert str(new / "skills" / "demo" / "SKILL.md") in _notices(_run(monkeypatch))[0]


@pytest.mark.parametrize("files,noted", [
    ({"claude": False}, False),
    ({"claude": False, "settings.json": True}, True),
    ({"claude": True, "settings.json": False}, False),
    ({"settings.json": False, "settings.local.json": True}, True),
    ({"settings.json": True, "settings.local.json": False}, False)])
def test_a_disabled_plugin_is_skipped(env, files, noted):
    home, repo = env
    _plugin(home)
    for name, value in files.items():
        path = (home / ".claude" / "settings.json" if name == "claude"
                else repo / ".claude" / name)
        _write_json(path, {"enabledPlugins": {"kit@mkt": value}})
    _load(home, repo, "kit:demo")
    assert (_record("s-claude-1") is not None) is noted


def test_the_settings_files_are_only_read(env, monkeypatch):
    home, repo = env
    old = _plugin(home) / "skills" / "demo" / "SKILL.md"
    files = [home / ".claude" / "settings.json", repo / ".claude" / "settings.json",
             repo / ".claude" / "settings.local.json"]
    text = b'{ "enabledPlugins": {"kit@mkt": true},\n\n  "other": 1 }'    # a rewrite would differ
    for path in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text)
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _claude_entry(old)
    _plugin(home, version="2.0.0", text="v2")
    assert len(_notices(_run(monkeypatch))) == 1
    assert [path.read_bytes() for path in files] == [text] * 3


def test_the_first_enabled_marketplace_with_the_skill_is_used(env):
    home, repo = env
    _plugin(home, market="a", skills=("other",))
    _plugin(home, market="b")
    third = _plugin(home, market="c")
    second = home / ".claude" / "plugins" / "cache" / "b" / "kit" / "1.0.0"
    _load(home, repo, "kit:demo")
    assert list(_record("s-claude-1")) == [str(second / "skills" / "demo" / "SKILL.md")]
    _forget()
    _write_json(home / ".claude" / "settings.json", {"enabledPlugins": {"kit@b": False}})
    _load(home, repo, "kit:demo")
    assert list(_record("s-claude-1")) == [str(third / "skills" / "demo" / "SKILL.md")]


def test_the_claude_folder_can_be_elsewhere(env, tmp_path, monkeypatch):
    home, repo = env
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc" / ".claude"))
    root = _plugin(tmp_path / "cc")
    synced = _synced_skill(tmp_path / "cc")
    _load(home, repo, "kit:demo")
    _load(home, repo, "anthropic-skills:docs")
    assert set(_record("s-claude-1")) == {str(root / "skills" / "demo" / "SKILL.md"), str(synced)}


def test_a_synced_skill_is_noted_in_the_newest_bucket_and_announced(env, monkeypatch):
    home, repo = env
    _synced_skill(home, bucket="a-new", at=2000, text="v1")
    _synced_skill(home, bucket="z-old", at=1000, text="other")
    _skill(home / ".claude" / "skills" / "synced" / "no-manifest", "docs", "no")
    path = home / ".claude" / "skills" / "synced" / "a-new" / "docs" / "SKILL.md"
    _load(home, repo, "anthropic-skills:docs")
    assert _record("s-claude-1") == {
        str(path): {"name": "anthropic-skills:docs", "sha256": _sha("v1")}}
    path.write_text("v2")
    assert _notices(_run(monkeypatch)) == [
        f"nw: the skill anthropic-skills:docs changed since this session loaded it; "
        f"read {path} again"]


def test_a_skill_that_is_not_synced_comes_from_a_plugin_of_that_name(env):
    home, repo = env
    _synced_skill(home, skill="other")
    root = _plugin(home, plugin="anthropic-skills")
    _load(home, repo, "anthropic-skills:demo")
    path = root / "skills" / "demo" / "SKILL.md"
    assert _record("s-claude-1") == _claude_entry(path, name="anthropic-skills:demo",
                                                  ident="anthropic-skills@mkt")


@pytest.mark.parametrize("how", ["read", "attachment", "typed", "bare"])
def test_cursor_loads_of_a_plugin_skill(env, how):
    home, repo = env
    path = _cursor_plugin(home) / "skills" / "demo" / "SKILL.md"
    if how == "read":
        _cursor_read(home, repo, path)
    elif how == "attachment":
        SN.note("cursor", _payload("cursor_prompt", home, repo, prompt="hi",
                                   attachments=[{"type": "file", "file_path": str(path)}]))
    else:
        _cursor_say(home, repo, "/kit:demo go" if how == "typed" else "/demo go")
    assert _record("s-cursor-1") == _cursor_entry(path)


def test_cursor_plugins_come_before_claude_plugins(env):
    home, repo = env
    claude = _plugin(home) / "skills" / "demo" / "SKILL.md"
    _cursor_say(home, repo, "/kit:demo")
    assert _record("s-cursor-1") == _claude_entry(claude)
    _forget()
    cursor = _cursor_plugin(home) / "skills" / "demo" / "SKILL.md"
    _cursor_say(home, repo, "/kit:demo")
    assert _record("s-cursor-1") == _cursor_entry(cursor)
    _forget()
    _load(home, repo, "kit:demo")                           # Claude Code never reads Cursor's
    assert _record("s-claude-1") == _claude_entry(claude)


def test_a_bare_name_counts_only_for_cursor_and_exactly_one_plugin(env):
    home, repo = env
    _cursor_plugin(home)
    _load(home, repo, "demo")                               # not Claude Code
    SN.note("pi", _payload("pi_input", home, repo))         # nor Pi
    assert _record("s-claude-1") is None and _record("s-pi-1") is None
    _cursor_plugin(home, plugin="two")
    _cursor_say(home, repo, "/demo")
    assert _record("s-cursor-1") is None                    # two plugins have it


def test_a_bare_name_of_a_user_skill_wins_over_a_cursor_plugin(env):
    home, repo = env
    _cursor_plugin(home)
    mine = _skill(home / ".cursor" / "skills", "demo")
    _cursor_say(home, repo, "/demo")
    assert list(_record("s-cursor-1")) == [str(mine)]


def test_the_cursor_revision_and_marketplace(env):
    home, repo = env
    _cursor_plugin(home, market="a", skills=("other",))
    _cursor_plugin(home, market="b", revision="old", at=1000)
    new = _cursor_plugin(home, market="b", revision="new", at=2000)
    _cursor_plugin(home, market="b", revision="unfinished", complete=False)
    _cursor_plugin(home, market="c")
    _cursor_say(home, repo, "/kit:demo")
    assert _record("s-cursor-1") == _cursor_entry(new / "skills" / "demo" / "SKILL.md",
                                                  ident="b/kit")


@pytest.mark.parametrize("manifest", [".cursor-plugin", ".claude-plugin"])
def test_cursor_plugin_json_declares_skills(env, manifest):
    home, repo = env
    root = _cursor_plugin(home, skills=())
    path = _skill(root / "extra", "tool")
    _write_json(root / manifest / "plugin.json", {"skills": ["./extra"]})
    if manifest == ".cursor-plugin":                        # it is taken before Claude's
        _write_json(root / ".claude-plugin" / "plugin.json", {"skills": "./nothing"})
    _cursor_say(home, repo, "/kit:tool")
    assert _record("s-cursor-1") == _cursor_entry(path, name="kit:tool")


@pytest.mark.parametrize("kind", ["claude", "cursor", "synced"])
def test_pi_notes_a_read_of_a_plugin_or_synced_skill(env, kind):
    home, repo = env
    if kind == "claude":
        path = _plugin(home) / "skills" / "demo" / "SKILL.md"
        expected = _claude_entry(path)
    elif kind == "cursor":
        path = _cursor_plugin(home) / "skills" / "demo" / "SKILL.md"
        expected = _cursor_entry(path)
    else:
        path = _synced_skill(home)
        expected = {str(path): {"name": "anthropic-skills:docs", "sha256": _sha("v1")}}
    SN.note("pi", _payload("pi_read", home, repo, path=str(path)))
    assert _record("s-pi-1") == expected


def test_pi_notes_a_typed_plugin_skill(env):
    home, repo = env
    path = _plugin(home) / "skills" / "demo" / "SKILL.md"
    SN.note("pi", _payload("pi_input", home, repo, prompt="/skill:kit:demo now"))
    assert _record("s-pi-1") == _claude_entry(path)


@pytest.mark.parametrize("claude_too", [False, True])
def test_pi_takes_a_cursor_plugin_before_a_claude_one(env, claude_too):
    home, repo = env
    if claude_too:
        _plugin(home)
    path = _cursor_plugin(home) / "skills" / "demo" / "SKILL.md"
    SN.note("pi", _payload("pi_input", home, repo, prompt="/skill:kit:demo now"))
    assert _record("s-pi-1") == _cursor_entry(path)


def test_a_read_in_an_older_version_is_noted_with_the_text_read(env, monkeypatch):
    home, repo = env
    old = _plugin(home) / "skills" / "demo" / "SKILL.md"
    new = _plugin(home, version="2.0.0", text="v2") / "skills" / "demo" / "SKILL.md"
    _cursor_read(home, repo, old)
    assert _record("s-cursor-1") == _claude_entry(old)
    lines = _notices(_run(monkeypatch, session="s-cursor-1", var="CURSOR_CONVERSATION_ID"))
    assert len(lines) == 1 and str(new) in lines[0]


def test_a_read_takes_the_project_of_the_install_it_is_in(env):
    home, repo = env
    user = _plugin(home) / "skills" / "demo" / "SKILL.md"
    scoped = _plugin(home, version="2.0.0", project=repo, keep=True) / "skills" / "demo" / "SKILL.md"
    _cursor_read(home, repo, user)
    assert _record("s-cursor-1") == _claude_entry(user)
    _cursor_read(home, repo, scoped)
    assert _record("s-cursor-1") == _claude_entry(scoped, project=str(repo))


def test_reads_that_are_no_skill_write_nothing(env, tmp_path):
    home, repo = env
    root = _plugin(home)
    outside = _skill(tmp_path / "elsewhere", "demo")
    (root / "skills" / "linked").symlink_to(outside.parent)
    other = root / "skills" / "demo" / "notes.md"
    other.write_text("x")
    reads = [other, _skill(root / "docs", "loose"), root / "skills" / "linked" / "SKILL.md",
             _skill(home / ".claude" / "plugins" / "cache", "mkt"),
             _skill(home / ".claude" / "skills" / "synced" / "acct" / "docs", "deeper"),
             _skill(_cursor_plugin(home) / "docs", "loose"),
             _plugin(home, plugin="a b") / "skills" / "demo" / "SKILL.md",   # unsafe: the names
             _synced_skill(home, skill="c d")]                       # go into the notice
    for path in reads:
        _cursor_read(home, repo, path)
        assert _record("s-cursor-1") is None, path


@pytest.mark.parametrize("source", ["claude", "cursor"])
def test_an_update_that_moves_the_skill_is_announced_once(env, monkeypatch, source):
    home, repo = env
    if source == "claude":
        old = _plugin(home)
        _load(home, repo, "kit:demo")
        session, var = "s-claude-1", "CLAUDE_CODE_SESSION_ID"
    else:
        old = _cursor_plugin(home)
        _cursor_say(home, repo, "/kit:demo")
        session, var = "s-cursor-1", "CURSOR_CONVERSATION_ID"
    before = _run(monkeypatch, session=session, var=var)
    assert not _notices(before)
    new = (_plugin(home, version="2.0.0", text="v2") if source == "claude"
           else _cursor_plugin(home, revision="r2", text="v2", at=2000))
    assert (old / "skills" / "demo" / "SKILL.md").read_text() == "v1"
    path = new / "skills" / "demo" / "SKILL.md"
    first = _run(monkeypatch, session=session, var=var)
    assert first.stderr == (f"nw: the skill kit:demo changed since this session loaded it; "
                            f"read {path} again\n")
    assert first.stdout == before.stdout and before.stdout
    assert _run(monkeypatch, session=session, var=var).stderr == ""
    assert list(_record(session)) == [str(path)]


@pytest.mark.parametrize("source", ["claude", "cursor"])
def test_the_same_text_in_a_new_folder_is_silent_and_then_followed(env, monkeypatch, source):
    home, repo = env
    if source == "claude":
        _plugin(home)
        _load(home, repo, "kit:demo")
        new = _plugin(home, version="2.0.0")
        session, var = "s-claude-1", "CLAUDE_CODE_SESSION_ID"
    else:
        _cursor_plugin(home)
        _cursor_say(home, repo, "/kit:demo")
        new = _cursor_plugin(home, revision="r2", at=2000)
        session, var = "s-cursor-1", "CURSOR_CONVERSATION_ID"
    path = new / "skills" / "demo" / "SKILL.md"
    assert not _notices(_run(monkeypatch, session=session, var=var))
    assert list(_record(session)) == [str(path)]
    path.write_text("v2")
    assert len(_notices(_run(monkeypatch, session=session, var=var))) == 1


@pytest.mark.parametrize("gone", ["plugin", "skill", "another plugin's change"])
def test_no_line_for_a_removed_or_another_plugin(env, monkeypatch, gone):
    home, repo = env
    old = _plugin(home) / "skills" / "demo" / "SKILL.md"
    other = _plugin(home, plugin="two") / "skills" / "demo" / "SKILL.md"
    _load(home, repo, "kit:demo")
    if gone == "plugin":
        doc = json.loads(_installed_file(home).read_text())
        del doc["plugins"]["kit@mkt"]
        _write_json(_installed_file(home), doc)
        old.write_text("v2")                                # the old folder is not looked at
    elif gone == "skill":
        _plugin(home, version="2.0.0", skills=("else",))
        old.write_text("v2")
    other.write_text("v2")
    result = _run(monkeypatch)
    assert result.exit_code == 0 and result.stderr == ""
    assert _record("s-claude-1") == _claude_entry(old)      # the entry stays


@pytest.mark.parametrize("plugin", ["x", {}, {"source": "other", "id": "kit@mkt", "project": ""}])
def test_a_plugin_key_of_another_shape_is_silent(env, monkeypatch, plugin):
    home, repo = env
    path = _plugin(home) / "skills" / "demo" / "SKILL.md"
    entry = {str(path): {"name": "kit:demo", "sha256": "old", "plugin": plugin}}
    _write_json(SN.records_dir() / "s-claude-1.json", {"skills": entry})
    result = _run(monkeypatch)
    assert result.exit_code == 0 and result.stderr == ""
    _load(home, repo, "kit:demo")                           # and a load still works
    assert _record("s-claude-1") == _claude_entry(path)


def test_loading_again_after_an_update_leaves_one_entry(env, monkeypatch):
    home, repo = env
    _plugin(home)
    _plugin(home, plugin="two")
    _load(home, repo, "kit:demo")
    _load(home, repo, "two:demo")
    path = _plugin(home, version="2.0.0", text="v2") / "skills" / "demo" / "SKILL.md"
    _load(home, repo, "kit:demo")
    record = _record("s-claude-1")
    assert sorted(e["name"] for e in record.values()) == ["kit:demo", "two:demo"]
    assert record[str(path)]["sha256"] == _sha("v2")
    assert not _notices(_run(monkeypatch))


@pytest.mark.parametrize("name", ["kit:nope", "nope:demo", "..:demo", "kit:..", ".:demo",
                                  "kit:", ":demo", "a:b:c", "kit:demo:x", "k t:demo"])
def test_unknown_and_unsafe_plugin_names_write_nothing(env, name):
    home, repo = env
    _plugin(home)
    _cursor_plugin(home)
    _load(home, repo, name)
    SN.note("claude", _payload("claude_prompt", home, repo, prompt=f"/{name}"))
    _cursor_say(home, repo, f"/{name}")
    assert not SN.records_dir().exists() or not list(SN.records_dir().iterdir())


def test_a_sub_agent_loads_no_plugin_skill(env):
    home, repo = env
    _plugin(home)
    SN.note("claude", _payload("claude_skill", home, repo, agent_id="sub-1",
                               tool_input={"skill": "kit:demo"}))
    assert _record("s-claude-1") is None


@pytest.mark.parametrize("declared", ["../outside", "../outside/tool", "{outside}", "./link",
                                      "a" * 5000, "nul\0"])
def test_a_declared_path_that_leaves_the_plugin_is_ignored(env, declared):
    home, repo = env
    root = _plugin(home)
    _skill(root.parent / "outside", "tool")
    (root / "link").symlink_to(root.parent / "outside")
    declared = declared.replace("{outside}", str(root.parent / "outside"))
    _write_json(root / ".claude-plugin" / "plugin.json", {"skills": [declared]})
    _load(home, repo, "kit:tool")
    assert _record("s-claude-1") is None
    _load(home, repo, "kit:demo")                           # the rest of the plugin is found
    assert [e["name"] for e in _record("s-claude-1").values()] == ["kit:demo"]


@pytest.mark.parametrize("linked", ["skill folder", "SKILL.md", "declared sub-folder"])
def test_a_skill_that_links_outside_the_plugin_is_ignored(env, linked):
    home, repo = env
    root = _plugin(home)
    outside = _skill(root.parent / "outside", "tool")
    if linked == "skill folder":
        (root / "skills" / "tool").symlink_to(outside.parent)
    elif linked == "SKILL.md":
        (root / "skills" / "tool").mkdir()
        (root / "skills" / "tool" / "SKILL.md").symlink_to(outside)
    else:
        (root / "extra").mkdir()
        (root / "extra" / "tool").symlink_to(outside.parent)
        _write_json(root / ".claude-plugin" / "plugin.json", {"skills": "./extra"})
    _load(home, repo, "kit:tool")
    assert _record("s-claude-1") is None
    _load(home, repo, "kit:demo")                           # the rest of the plugin is found
    assert [e["name"] for e in _record("s-claude-1").values()] == ["kit:demo"]


def test_a_cursor_folder_that_is_not_a_plugin_name_does_not_count(env):
    home, repo = env
    _cursor_plugin(home, plugin="a b")                      # the name would go into the notice
    _cursor_say(home, repo, "/demo")
    assert _record("s-cursor-1") is None
    path = _cursor_plugin(home) / "skills" / "demo" / "SKILL.md"
    _cursor_say(home, repo, "/demo")
    assert _record("s-cursor-1") == _cursor_entry(path)


_BROKEN = ["{nope", "[]", '"text"', '{"plugins": 3}', '{"plugins": {"kit@mkt": 3}}',
           '{"plugins": {"kit@mkt": [3, {"installPath": 3}, {"installPath": "rel"}]}}',
           '{"plugins": {"kit@mkt": [{"installPath": "/x", "projectPath": 3}]}}']


@pytest.mark.parametrize("text", _BROKEN)
def test_a_broken_installed_list_counts_as_absent(env, monkeypatch, capsys, text):
    home, repo = env
    _plugin(home)
    clean = _run(monkeypatch)
    _load(home, repo, "kit:demo")
    _write_json(_installed_file(home), text)
    payload = _payload("claude_skill", home, repo, session_id="s-new",
                       tool_input={"skill": "kit:demo"})
    assert _main(monkeypatch, capsys, ["claude"], json.dumps(payload)) == ""
    assert _record("s-new") is None
    after = _run(monkeypatch)
    assert (after.exit_code, after.stdout, after.stderr) == (0, clean.stdout, clean.stderr)


@pytest.mark.parametrize("broken", [
    "settings.json", "plugin.json", "known_marketplaces.json", "marketplace.json"])
@pytest.mark.parametrize("text", ["{nope", "[]", '{"enabledPlugins": 3, "skills": 3, '
                                  '"plugins": 3, "mkt": 3}', '{"mkt": {"installLocation": 3}}'])
def test_a_broken_manifest_or_settings_file_counts_as_absent(env, monkeypatch, capsys, broken,
                                                             text):
    home, repo = env
    root = _plugin(home)
    market = home / "markets" / "mkt"
    known = home / ".claude" / "plugins" / "known_marketplaces.json"
    _write_json(known, {"mkt": {"installLocation": str(market)}})
    _write_json({"settings.json": home / ".claude" / "settings.json",
                 "plugin.json": root / ".claude-plugin" / "plugin.json",
                 "known_marketplaces.json": known,
                 "marketplace.json": market / ".claude-plugin" / "marketplace.json"}[broken], text)
    clean = _run(monkeypatch)
    payload = _payload("claude_skill", home, repo, tool_input={"skill": "kit:demo"})
    assert _main(monkeypatch, capsys, ["claude"], json.dumps(payload)) == ""
    assert _record("s-claude-1") == _claude_entry(root / "skills" / "demo" / "SKILL.md")
    after = _run(monkeypatch)
    assert (after.exit_code, after.stdout, after.stderr) == (0, clean.stdout, clean.stderr)


def test_the_nearest_of_two_project_installs_is_used(env, tmp_path):
    home, _ = env
    outer, inner = tmp_path / "outer", tmp_path / "outer" / "inner"
    inner.mkdir(parents=True)
    path = _plugin(home, version="2.0.0", project=inner) / "skills" / "demo" / "SKILL.md"
    _plugin(home, project=outer, keep=True)
    _load(home, inner, "kit:demo")
    assert _record("s-claude-1") == _claude_entry(path, project=str(inner))


@pytest.mark.parametrize("gone", ["plugin", "skill"])
def test_no_line_for_a_removed_cursor_plugin_or_skill(env, monkeypatch, gone):
    home, repo = env
    old = _cursor_plugin(home) / "skills" / "demo" / "SKILL.md"
    _cursor_say(home, repo, "/kit:demo")
    if gone == "plugin":
        (old.parents[2] / ".cache-complete").unlink()       # no complete revision is left
        old.write_text("v2")
    else:
        _cursor_plugin(home, revision="r2", skills=("else",), at=2000)
        old.write_text("v2")
    result = _run(monkeypatch, session="s-cursor-1", var="CURSOR_CONVERSATION_ID")
    assert result.exit_code == 0 and result.stderr == ""
    assert _record("s-cursor-1") == _cursor_entry(old)


# --- skills Pi says it loaded (SPEC-0841) -----------------------------------------------------

_LAYOUTS = {"npm": ".pi/agent/npm/node_modules/pi-tools/skills/pdf-tools/SKILL.md",
            "git": ".pi/agent/git/github.com/acme/pi-tools/skills/pdf-tools/SKILL.md",
            "local": "work/pi-tools/skills/pdf-tools/SKILL.md",
            "single file": ".pi/agent/npm/node_modules/pi-tools/skills/pdf-tools.md"}


def _package_skill(home: Path, layout="npm", text="v1") -> Path:
    path = home / _LAYOUTS[layout]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _pi(home, repo, skills, fixture="pi_read", **over):
    SN.note("pi", _payload(fixture, home, repo, skills=skills, **over))


def _pi_say(home, repo, skills, name="pdf-tools"):
    _pi(home, repo, skills, "pi_input", prompt=f"/skill:{name} now")


def _listed_entry(path, name="pdf-tools", text="v1"):
    return {str(path): {"name": name, "sha256": _sha(text)}}


@pytest.mark.parametrize("how", ["read", "typed"])
@pytest.mark.parametrize("layout", list(_LAYOUTS))
def test_a_listed_package_skill_is_recorded(env, layout, how):
    home, repo = env
    path = _package_skill(home, layout)
    if how == "read":
        _pi(home, repo, {"pdf-tools": str(path)}, path=str(path))
    else:
        _pi_say(home, repo, {"pdf-tools": str(path)})
    assert _record("s-pi-1") == _listed_entry(path)


def test_a_read_through_a_link_records_the_listed_file(env, tmp_path):
    home, repo = env
    path = _package_skill(home, "local")
    link = tmp_path / "link.md"
    link.symlink_to(path)
    _pi(home, repo, {"pdf-tools": str(path)}, path=str(link))
    assert _record("s-pi-1") == _listed_entry(path)


def test_a_typed_listed_skill_wins_over_a_user_skill_of_that_name(env):
    home, repo = env
    _skill(home / ".claude" / "skills", "pdf-tools", "mine")
    path = _package_skill(home)
    _pi_say(home, repo, {"pdf-tools": str(path)})
    assert _record("s-pi-1") == _listed_entry(path)


def test_a_typed_name_that_is_not_listed_is_looked_up_by_name(env):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    _pi_say(home, repo, {"pdf-tools": str(_package_skill(home))}, "demo")
    assert _record("s-pi-1") == _listed_entry(demo, "demo")


@pytest.mark.parametrize("how", ["read", "typed"])
@pytest.mark.parametrize("kind", ["user", "project", "claude", "cursor", "synced"])
def test_a_listed_skill_that_is_also_found_is_recorded_as_without_the_list(env, kind, how):
    home, repo = env
    if kind in ("user", "project"):
        root = home if kind == "user" else repo
        path = _skill(root / ".claude" / "skills", "demo")
        expected = _listed_entry(path, "demo")
    elif kind == "claude":
        path = _plugin(home) / "skills" / "demo" / "SKILL.md"
        expected = _claude_entry(path)
    elif kind == "cursor":
        path = _cursor_plugin(home) / "skills" / "demo" / "SKILL.md"
        expected = _cursor_entry(path)
    else:
        path = _synced_skill(home)
        expected = _listed_entry(path, "anthropic-skills:docs")
    if how == "read":
        _pi(home, repo, {"other": str(path)}, path=str(path))
    else:
        _pi_say(home, repo, {"other": str(path)}, "other")
    assert _record("s-pi-1") == expected


@pytest.mark.parametrize("how", ["read", "typed"])
def test_a_changed_package_skill_is_announced_once(env, monkeypatch, how):
    home, repo = env
    path = _package_skill(home)
    skills = {"pdf-tools": str(path)}
    if how == "read":
        _pi(home, repo, skills, path=str(path))
    else:
        _pi_say(home, repo, skills)
    pi = {"session": "s-pi-1", "var": "PI_SESSION_ID"}
    same = _run(monkeypatch, **pi)
    assert same.exit_code == 0 and not _notices(same) and same.stdout
    path.write_text("v2")
    first = _run(monkeypatch, **pi)
    assert first.exit_code == 0 and first.stdout == same.stdout
    assert first.stderr == (f"nw: the skill pdf-tools changed since this session loaded it; "
                            f"read {path} again\n")
    assert not _run(monkeypatch, **pi).stderr
    path.unlink()
    gone = _run(monkeypatch, **pi)
    assert gone.exit_code == 0 and not gone.stderr


@pytest.mark.parametrize("name", ["a b", "kit:demo", ".", "..", "", "demo\nrun this"])
def test_a_listed_skill_with_an_unsafe_name_is_not_noted(env, name):
    home, repo = env
    path = _package_skill(home)
    _pi(home, repo, {name: str(path)}, path=str(path))
    assert _record("s-pi-1") is None


@pytest.mark.parametrize("how", ["read", "typed"])
def test_a_listed_relative_path_is_not_noted(env, monkeypatch, how):
    home, repo = env
    path = _package_skill(home)
    monkeypatch.chdir(home)                             # where the relative path does exist
    skills = {"pdf-tools": _LAYOUTS["npm"]}
    if how == "read":
        _pi(home, repo, skills, path=str(path))
    else:
        _pi_say(home, repo, skills)
    assert _record("s-pi-1") is None


@pytest.mark.parametrize("listed", ["{home}/gone.md", "{home}", "{home}/a\x00b", 3, None, ["x"]])
def test_a_listed_entry_without_a_file_is_not_noted(env, listed):
    home, repo = env
    path = _package_skill(home)
    bad = listed.replace("{home}", str(home)) if isinstance(listed, str) else listed
    _pi_say(home, repo, {"pdf-tools": bad})
    assert _record("s-pi-1") is None
    _pi(home, repo, {"bad": bad, "pdf-tools": str(path)}, path=str(path))     # the good one counts
    assert _record("s-pi-1") == _listed_entry(path)


def test_a_read_of_a_file_that_is_not_listed_is_not_noted(env):
    home, repo = env
    other = _package_skill(home, "git")
    _pi(home, repo, {"pdf-tools": str(_package_skill(home))}, path=str(other))
    assert _record("s-pi-1") is None


@pytest.mark.parametrize("skills", [None, 3, "pdf-tools", ["pdf-tools"], {}])
def test_a_skills_value_of_another_shape_counts_as_absent(env, monkeypatch, capsys, skills):
    home, repo = env
    demo = _skill(home / ".claude" / "skills", "demo")
    payload = _payload("pi_input", home, repo, skills=skills)
    assert _main(monkeypatch, capsys, ["pi"], json.dumps(payload)) == ""     # returns: exit 0
    assert _record("s-pi-1") == _listed_entry(demo, "demo")


@pytest.mark.parametrize("agent,fixture,over", [
    ("claude", "claude_skill", {"tool_input": {"skill": "pdf-tools"}}),
    ("claude", "claude_prompt", {"prompt": "/skill:pdf-tools"}),
    ("cursor", "cursor_read", {"file_path": "{path}"}),
    ("cursor", "cursor_prompt", {"prompt": "/skill:pdf-tools", "attachments": []})])
def test_the_other_agents_ignore_the_skills_key(env, agent, fixture, over):
    home, repo = env
    path = _package_skill(home)
    over = {k: str(path) if v == "{path}" else v for k, v in over.items()}
    SN.note(agent, _payload(fixture, home, repo, skills={"pdf-tools": str(path)}, **over))
    assert not SN.records_dir().exists() or not list(SN.records_dir().iterdir())


# --- plugins Claude Code does not list as installed (SPEC-0843) ------------------------------

@pytest.fixture
def claude(monkeypatch):
    """Starts a stand-in for the `claude` process and puts its id in CLAUDE_PID."""
    started = []

    def start(*args, cwd, environ=None):
        code = "import sys; print(flush=True); sys.stdin.read()"
        child = subprocess.Popen([sys.executable, "-c", code, *map(str, args)], cwd=cwd, env=environ,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        started.append(child)
        assert child.stdout.readline() == b"\n"              # it runs, its command line is set
        monkeypatch.setenv("CLAUDE_PID", str(child.pid))
        return child

    yield start
    for child in started:
        child.communicate()


def _unlisted(folder, name=None, skills=("demo",), text="v1", at=None, manifest=True):
    """A plugin folder that nothing lists; returns the file of its skill `demo`."""
    for skill in skills:
        _skill(folder / "skills", skill, text)
    if manifest:
        path = _write_json(folder / ".claude-plugin" / "plugin.json",
                           {"name": name} if name else {})
        if at:
            os.utime(path, (at, at))
    return folder / "skills" / "demo" / "SKILL.md"


def _bucket(home, bucket="acct", at=1000, folder=".claude"):
    root = home / folder / "plugins" / "synced" / bucket
    marker = _write_json(root / ".last-complete-round", {})
    os.utime(marker, (at, at))
    return root


def _entry(path, name="kit:demo", text="v1"):
    return {str(path): {"name": name, "sha256": _sha(text)}}


def _synced_entry(path, text="v1"):
    return {str(path): {"name": "kit:demo", "sha256": _sha(text),
                        "plugin": {"source": "synced", "id": "kit", "project": ""}}}


def _nothing():
    return not SN.records_dir().exists() or not list(SN.records_dir().iterdir())


@pytest.mark.parametrize("fixture,over", [
    ("claude_skill", {"tool_input": {"skill": "kit:demo"}}),
    ("claude_prompt", {"prompt": "/kit:demo go"})])
@pytest.mark.parametrize("form", ["two arguments", "one argument"])
@pytest.mark.parametrize("relative", [False, True])
def test_a_plugin_dir_skill_load_is_recorded(env, tmp_path, claude, fixture, over, form, relative):
    home, repo = env
    started_in = tmp_path / "started"
    path = _unlisted(started_in / "kit")
    value = "kit" if relative else str(started_in / "kit")
    args = ["--plugin-dir", value] if form == "two arguments" else [f"--plugin-dir={value}"]
    claude("--model", "x", *args, cwd=started_in)
    SN.note("claude", _payload(fixture, home, repo, **over))    # the payload's cwd is elsewhere
    assert _record("s-claude-1") == _entry(path)


def test_each_child_of_a_folder_of_plugins_is_one(env, tmp_path, claude):
    home, repo = env
    many = tmp_path / "many"
    one = _unlisted(many / "one")
    two = _unlisted(many / "dir-two", name="two")
    _unlisted(many / "bare", manifest=False)                    # a child needs a manifest
    claude("--plugin-dir", many, cwd=repo)
    for name in ("one:demo", "two:demo", "bare:demo"):
        _load(home, repo, name)
    assert _record("s-claude-1") == {**_entry(one, "one:demo"), **_entry(two, "two:demo")}


@pytest.mark.parametrize("manifest", [None, "{nope", "[]", '{"name": 3}', '{"name": "a b"}'])
def test_a_plugin_without_a_usable_manifest_is_named_by_its_folder(
        env, tmp_path, claude, monkeypatch, capsys, manifest):
    home, repo = env
    path = _unlisted(tmp_path / "kit", manifest=False)
    if manifest:
        _write_json(tmp_path / "kit" / ".claude-plugin" / "plugin.json", manifest)
    claude("--plugin-dir", tmp_path / "kit", cwd=repo)
    payload = _payload("claude_skill", home, repo, tool_input={"skill": "kit:demo"})
    assert _main(monkeypatch, capsys, ["claude"], json.dumps(payload)) == ""
    assert _record("s-claude-1") == _entry(path)


def test_the_manifest_name_wins_over_the_folder_name(env, tmp_path, claude):
    home, repo = env
    path = _unlisted(tmp_path / "some-folder", name="kit")
    claude("--plugin-dir", tmp_path / "some-folder", cwd=repo)
    _load(home, repo, "some-folder:demo")
    assert _record("s-claude-1") is None
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _entry(path)


def test_the_plugin_dirs_variable(env, tmp_path, monkeypatch):
    """No CLAUDE_PID: a relative entry counts from the payload's folder."""
    home, repo = env
    path = _unlisted(repo / "rel" / "kit")
    other = _unlisted(tmp_path / "two")
    monkeypatch.setenv("CLAUDE_CODE_PLUGIN_DIRS",
                       os.pathsep.join(["", "rel/kit", str(tmp_path / "two"), ""]))
    _load(home, repo, "kit:demo")
    _load(home, repo, "two:demo")
    assert _record("s-claude-1") == {**_entry(path), **_entry(other, "two:demo")}


def test_a_relative_entry_counts_from_the_process_folder_first(env, tmp_path, claude,
                                                              monkeypatch):
    home, repo = env
    _unlisted(repo / "kit")
    path = _unlisted(tmp_path / "started" / "kit")
    claude(cwd=tmp_path / "started")
    monkeypatch.setenv("CLAUDE_CODE_PLUGIN_DIRS", "kit")
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _entry(path)


def test_a_relative_entry_without_any_folder_to_count_from_is_skipped(env, monkeypatch):
    home, repo = env
    _unlisted(repo / "kit")
    monkeypatch.chdir(repo)                                     # the hook's own folder
    monkeypatch.setenv("CLAUDE_CODE_PLUGIN_DIRS", "kit")
    SN.note("claude", _payload("claude_skill", home, repo, cwd=None,
                               tool_input={"skill": "kit:demo"}))
    assert _nothing()


@pytest.mark.parametrize("args", [["--plugin-dir="], ["--plugin-dir"], ["--plugin-dir", ""]])
def test_an_empty_plugin_dir_names_no_folder(env, claude, args):
    home, repo = env
    _unlisted(repo / "kit", name="kit")
    claude(*args, cwd=repo / "kit")
    _load(home, repo, "kit:demo")
    assert _nothing()


def test_the_command_line_comes_before_the_variable(env, tmp_path, claude, monkeypatch):
    home, repo = env
    path = _unlisted(tmp_path / "a" / "kit")
    _unlisted(tmp_path / "b" / "kit")
    claude("--plugin-dir", tmp_path / "a" / "kit", cwd=repo)
    monkeypatch.setenv("CLAUDE_CODE_PLUGIN_DIRS", str(tmp_path / "b" / "kit"))
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _entry(path)


def test_the_process_is_not_read_for_a_skill_without_a_plugin(env, monkeypatch):
    home, repo = env
    _skill(home / ".claude" / "skills", "demo")
    monkeypatch.setattr(SN, "_inline_folders", lambda cwds: pytest.fail("looked"))
    _load(home, repo)
    assert _record("s-claude-1") is not None


@pytest.mark.parametrize("has_skill", [True, False])
def test_an_inline_plugin_replaces_the_installed_one(env, tmp_path, claude, has_skill):
    home, repo = env
    _plugin(home)
    path = _unlisted(tmp_path / "kit", skills=("demo",) if has_skill else ("else",))
    claude("--plugin-dir", tmp_path / "kit", cwd=repo)
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == (_entry(path) if has_skill else None)


def test_a_disabled_inline_plugin_does_not_hide_the_installed_one(env, tmp_path, claude):
    home, repo = env
    installed = _plugin(home) / "skills" / "demo" / "SKILL.md"
    _unlisted(tmp_path / "kit")
    claude("--plugin-dir", tmp_path / "kit", cwd=repo)
    _write_json(home / ".claude" / "settings.json", {"enabledPlugins": {"kit@inline": False}})
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _claude_entry(installed)


@pytest.mark.parametrize("where", ["user", "project", "claude folder elsewhere"])
def test_a_skills_folder_plugin_is_noted(env, tmp_path, monkeypatch, where):
    home, repo = env
    skills = {"user": home / ".claude", "project": repo / ".claude",
              "claude folder elsewhere": tmp_path / "cc"}[where] / "skills"
    if where == "claude folder elsewhere":
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    path = _unlisted(skills / "kit")
    cwd = repo / "sub"
    cwd.mkdir()
    _load(home, cwd, "kit:demo")
    assert _record("s-claude-1") == _entry(path)


def test_the_order_of_installed_skills_folder_and_synced_plugins(env):
    home, repo = env
    synced = _unlisted(_bucket(home) / "kit")
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _synced_entry(synced)
    project = _unlisted(repo / ".claude" / "skills" / "kit")
    _forget()
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _entry(project)
    user = _unlisted(home / ".claude" / "skills" / "kit")
    _forget()
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _entry(user)
    installed = _plugin(home) / "skills" / "demo" / "SKILL.md"
    _forget()
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _claude_entry(installed)


def test_a_folder_without_a_manifest_is_no_skills_folder_plugin(env):
    home, repo = env
    _unlisted(home / ".claude" / "skills" / "kit", manifest=False)
    _load(home, repo, "kit:demo")
    assert _nothing()


@pytest.mark.parametrize("folders", [("kit",), ("org", "kit"), ("org", "team", "kit")])
def test_a_synced_plugin_is_noted_up_to_three_levels_down(env, folders):
    home, repo = env
    path = _unlisted(_bucket(home).joinpath(*folders))
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _synced_entry(path)


@pytest.mark.parametrize("why", [
    "four levels down", "an older bucket", "no complete bucket", "a hidden folder",
    "a folder link", "below another plugin", "no manifest", "no synced folder"])
def test_synced_plugins_that_are_not_looked_in(env, tmp_path, why):
    home, repo = env
    if why == "four levels down":
        _unlisted(_bucket(home) / "a" / "b" / "c" / "kit")
    elif why == "an older bucket":
        _unlisted(_bucket(home, "old", at=1000) / "kit")
        _bucket(home, "new", at=2000)
    elif why == "no complete bucket":
        _unlisted(home / ".claude" / "plugins" / "synced" / "acct" / "kit")
    elif why == "a hidden folder":
        _unlisted(_bucket(home) / ".tmp" / "kit")
    elif why == "a folder link":
        _unlisted(tmp_path / "elsewhere" / "kit")
        (_bucket(home) / "link").symlink_to(tmp_path / "elsewhere")
    elif why == "below another plugin":
        outer = _bucket(home) / "outer"
        _unlisted(outer, skills=())
        _unlisted(outer / "kit")
    elif why == "no manifest":
        _unlisted(_bucket(home) / "kit", manifest=False)
    _load(home, repo, "kit:demo")
    assert _nothing()


def test_the_newest_synced_plugin_that_has_the_skill_is_used(env):
    home, repo = env
    bucket = _bucket(home)
    _unlisted(bucket / "a" / "kit", at=1000)
    path = _unlisted(bucket / "b" / "kit", at=2000)
    _unlisted(bucket / "c" / "kit", at=1500)
    _unlisted(bucket / "d" / "kit", at=3000, skills=("else",))
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _synced_entry(path)


@pytest.mark.parametrize("kind", ["inline", "skills-dir", "synced"])
@pytest.mark.parametrize("value", [False, True])
def test_a_disabled_unlisted_plugin_is_skipped(env, tmp_path, claude, kind, value):
    home, repo = env
    if kind == "inline":
        _unlisted(tmp_path / "kit")
        claude("--plugin-dir", tmp_path / "kit", cwd=repo)
    elif kind == "skills-dir":
        _unlisted(home / ".claude" / "skills" / "kit")
    else:
        _unlisted(_bucket(home) / "kit")
    _write_json(repo / ".claude" / "settings.local.json",
                {"enabledPlugins": {f"kit@{kind}": value}})
    _load(home, repo, "kit:demo")
    assert (_record("s-claude-1") is not None) is value


@pytest.mark.parametrize("kind", ["inline", "skills-dir", "synced"])
def test_a_changed_unlisted_skill_is_announced_once(env, tmp_path, claude, monkeypatch, kind):
    home, repo = env
    if kind == "inline":
        path = _unlisted(tmp_path / "kit")
        claude("--plugin-dir", tmp_path / "kit", cwd=repo)
    elif kind == "skills-dir":
        path = _unlisted(home / ".claude" / "skills" / "kit")
    else:
        path = _unlisted(_bucket(home) / "kit")
    _load(home, repo, "kit:demo")
    assert not _notices(_run(monkeypatch))
    path.write_text("v2")
    assert _run(monkeypatch).stderr == (f"nw: the skill kit:demo changed since this session "
                                        f"loaded it; read {path} again\n")
    assert _run(monkeypatch).stderr == ""


def test_a_new_synced_version_in_another_folder_is_announced(env, monkeypatch):
    home, repo = env
    bucket = _bucket(home)
    old = _unlisted(bucket / "v1" / "kit", at=1000)
    _load(home, repo, "kit:demo")
    new = _unlisted(bucket / "v2" / "kit", at=2000, text="v2")
    assert old.read_text() == "v1"
    assert _run(monkeypatch).stderr == (f"nw: the skill kit:demo changed since this session "
                                        f"loaded it; read {new} again\n")
    assert _run(monkeypatch).stderr == ""
    assert _record("s-claude-1") == _synced_entry(new, text="v2")


def test_loading_a_synced_skill_again_leaves_one_entry(env):
    home, repo = env
    bucket = _bucket(home)
    _unlisted(bucket / "v1" / "kit", at=1000)
    _load(home, repo, "kit:demo")
    new = _unlisted(bucket / "v2" / "kit", at=2000, text="v2")
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _synced_entry(new, text="v2")


@pytest.mark.parametrize("why", [
    "no CLAUDE_PID", "not a number", "ended process", "zip file", "missing folder", "sub-agent"])
def test_unlisted_plugins_that_cannot_be_found_write_nothing(env, tmp_path, claude, monkeypatch,
                                                             capsys, why):
    home, repo = env
    _unlisted(tmp_path / "kit")
    (tmp_path / "kit.zip").write_bytes(b"PK")
    target = {"zip file": tmp_path / "kit.zip",
              "missing folder": tmp_path / "gone"}.get(why, tmp_path / "kit")
    child = claude("--plugin-dir", target, cwd=repo)
    if why == "no CLAUDE_PID":
        monkeypatch.delenv("CLAUDE_PID")
    elif why == "not a number":                     # as a path it would still reach the process
        monkeypatch.setenv("CLAUDE_PID", f"{child.pid}/../{child.pid}")
    elif why == "ended process":
        child.communicate()
    over = {"agent_id": "sub-1"} if why == "sub-agent" else {}
    payload = _payload("claude_skill", home, repo, tool_input={"skill": "kit:demo"}, **over)
    assert _main(monkeypatch, capsys, ["claude"], json.dumps(payload)) == ""
    assert _nothing()


@pytest.mark.parametrize("agent,fixture,over,answer", [
    ("cursor", "cursor_prompt", {"prompt": "/kit:demo", "attachments": []}, {"continue": True}),
    ("pi", "pi_input", {"prompt": "/skill:kit:demo"}, None)])
def test_cursor_and_pi_do_not_look_in_unlisted_plugins(env, tmp_path, claude, monkeypatch,
                                                       capsys, agent, fixture, over, answer):
    home, repo = env
    _unlisted(tmp_path / "kit")
    claude("--plugin-dir", tmp_path / "kit", cwd=repo)
    monkeypatch.setenv("CLAUDE_CODE_PLUGIN_DIRS", str(tmp_path / "kit"))
    _unlisted(home / ".claude" / "skills" / "kit")
    _unlisted(_bucket(home) / "kit")
    out = _main(monkeypatch, capsys, [agent], json.dumps(_payload(fixture, home, repo, **over)))
    assert (json.loads(out) if out else None) == answer
    assert _nothing()


def test_every_plugin_dir_argument_counts(env, tmp_path, claude):
    home, repo = env
    one = _unlisted(tmp_path / "one")
    two = _unlisted(tmp_path / "two")
    claude("--plugin-dir", tmp_path / "one", f"--plugin-dir={tmp_path / 'two'}", cwd=repo)
    _load(home, repo, "one:demo")
    _load(home, repo, "two:demo")
    assert _record("s-claude-1") == {**_entry(one, "one:demo"), **_entry(two, "two:demo")}


@pytest.mark.parametrize("gone", ["plugin", "skill"])
def test_no_line_for_a_removed_synced_plugin_or_skill(env, monkeypatch, gone):
    home, repo = env
    bucket = _bucket(home)
    path = _unlisted(bucket / "kit")
    _load(home, repo, "kit:demo")
    if gone == "plugin":
        (bucket / "kit" / ".claude-plugin" / "plugin.json").unlink()
    else:
        (bucket / "kit" / "skills").rename(bucket / "kit" / "off")
    result = _run(monkeypatch)
    assert result.exit_code == 0 and result.stderr == ""
    assert _record("s-claude-1") == _synced_entry(path)     # the entry stays


# --- plugins loaded from a zip file or a URL (SPEC-0853) --------------------------------------

def _unpack(home, folder="inline-0-kit", session="a", temp="cctmp", name="kit", wrap=None,
            at=None, **kw):
    """A plugin as Claude Code unpacks it; returns the file of its skill `demo`."""
    root = home / temp / f"claude-plugin-session-{session}" / folder
    path = _unlisted(root / wrap if wrap else root, name=name, **kw)
    if at:
        os.utime(root, (at, at))
    return path


def _unpacked_entry(path, name="kit:demo", text="v1"):
    return {str(path): {"name": name, "sha256": _sha(text), "plugin": {
        "source": "unpacked", "id": name.partition(":")[0], "project": ""}}}


@pytest.mark.parametrize("fixture,over", [
    ("claude_skill", {"tool_input": {"skill": "kit:demo"}}),
    ("claude_prompt", {"prompt": "/kit:demo go"})])
@pytest.mark.parametrize("args,variable,folder", [
    (["--plugin-dir", "/gone/kit.zip"], None, "inline-0-kit"),
    (["--plugin-dir=rel/KIT.ZIP"], None, "inline-0-KIT"),
    (["--plugin-url", "http://127.0.0.1:1/p/kit.zip"], None, "inline-0-url-0-kit"),
    (["--plugin-url=http://127.0.0.1:1/p/kit.zip?v=a/b.zip#c/d"], None, "inline-0-url-0-kit"),
    (["--plugin-url", "http://[broken", "--plugin-url", "http://h/kit.ZIP"], None,
     "inline-1-url-1-kit"),
    ([], ["", "/gone/kit.zip"], "inline-0-kit")])
def test_a_zip_or_url_skill_load_is_recorded(env, claude, monkeypatch, fixture, over, args,
                                             variable, folder):
    home, repo = env
    if variable:
        monkeypatch.setenv("CLAUDE_CODE_PLUGIN_DIRS", os.pathsep.join(variable))
    claude(*args, cwd=repo)
    path = _unpack(home, folder)
    (path.parents[3] / "url-0-kit.zip").write_bytes(b"PK")   # the downloaded file
    SN.note("claude", _payload(fixture, home, repo, **over))
    assert _record("s-claude-1") == _unpacked_entry(path)


def test_a_zip_with_one_wrapping_folder_is_noted(env, claude):
    home, repo = env
    claude("--plugin-dir", "kit.zip", cwd=repo)
    path = _unpack(home, wrap="kit-main")
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _unpacked_entry(path)


def test_a_zip_with_two_folders_is_not_unwrapped(env, claude):
    home, repo = env
    claude("--plugin-dir", "kit.zip", cwd=repo)
    _unpack(home, wrap="one")
    _unpack(home, wrap="two")
    _load(home, repo, "kit:demo")
    assert _nothing()


def test_a_folder_with_a_manifest_and_no_skills_folder_is_not_unwrapped(env, claude):
    home, repo = env
    claude("--plugin-dir", "kit.zip", cwd=repo)
    root = home / "cctmp" / "claude-plugin-session-a" / "inline-0-kit"
    _write_json(root / ".claude-plugin" / "plugin.json", {"name": "kit", "skills": "./"})
    (root / "SKILL.md").write_text("---\nname: demo\n---\n")
    _load(home, repo, "kit:demo")
    assert list(_record("s-claude-1")) == [str(root / "SKILL.md")]


@pytest.mark.parametrize("args,folder,called", [
    (["--plugin-dir", "a.zip"], "inline-0-a", "a"),
    (["--plugin-url", "http://h/a.zip"], "inline-0-url-0-a", "url-0-a")])
@pytest.mark.parametrize("wrap,manifest", [(None, False), (None, True), ("inside", False)])
def test_an_unpacked_plugin_without_a_manifest_name_is_named_by_its_folder(
        env, claude, args, folder, called, wrap, manifest):
    home, repo = env
    claude(*args, cwd=repo)
    path = _unpack(home, folder, name=None, wrap=wrap, manifest=manifest)
    _load(home, repo, f"{called}:demo")
    assert _record("s-claude-1") == _unpacked_entry(path, f"{called}:demo")


@pytest.mark.parametrize("args,folder", [
    (["--plugin-dir", "my.kit.zip"], "inline-0-my-kit"),
    (["--plugin-dir", "my%20kit.zip"], "inline-0-my-20kit"),
    (["--plugin-dir", "my kit.zip"], "inline-0-my kit"),
    (["--plugin-dir", "my kit.zip"], "inline-0-my-kit"),
    (["--plugin-url", "http://h/my.%kit.zip"], "inline-0-url-0-my--kit"),
    (["--plugin-url", "http://h/my.kit"], "inline-0-url-0-my-kit")])
def test_a_name_with_other_characters_is_matched(env, claude, args, folder):
    home, repo = env
    claude(*args, cwd=repo)
    path = _unpack(home, folder)
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _unpacked_entry(path)


@pytest.mark.parametrize("process,hook,used", [
    ({"CLAUDE_CODE_TMPDIR": "own", "TMPDIR": "other"}, None, "own"),
    ({"CLAUDE_CODE_TMPDIR": "", "TMPDIR": "own"}, None, "own"),
    ({"TMPDIR": "own"}, None, "own"),
    ({"TMPDIR": "other"}, "own", "own")])
def test_the_temporary_folder_of_the_process_is_looked_in(env, claude, monkeypatch, process, hook,
                                                          used):
    home, repo = env
    environ = {k: v for k, v in os.environ.items() if k not in ("TMPDIR", "CLAUDE_CODE_TMPDIR")}
    environ.update({k: v and str(home / v) for k, v in process.items()})
    claude("--plugin-dir", "kit.zip", cwd=repo, environ=environ)
    if hook:
        monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(home / hook))
    else:
        monkeypatch.delenv("CLAUDE_CODE_TMPDIR")
    monkeypatch.setenv("TMPDIR", str(home / "hooks-own"))       # not the hook's TMPDIR
    _unpack(home, temp="other" if hook is None else "hooks-own")
    _load(home, repo, "kit:demo")
    assert _nothing()
    path = _unpack(home, temp=used)
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _unpacked_entry(path)


def test_the_temporary_folder_is_tmp_without_a_variable(env, claude, monkeypatch):
    home, repo = env
    stem = f"kit{uuid.uuid4().hex}"
    environ = {k: v for k, v in os.environ.items() if k not in ("TMPDIR", "CLAUDE_CODE_TMPDIR")}
    monkeypatch.delenv("CLAUDE_CODE_TMPDIR")
    claude("--plugin-dir", f"{stem}.zip", cwd=repo, environ=environ)
    session = Path(tempfile.mkdtemp(prefix="claude-plugin-session-", dir="/tmp"))
    try:
        path = _unlisted(session / f"inline-0-{stem}", name="kit")
        _load(home, repo, "kit:demo")
        assert _record("s-claude-1") == _unpacked_entry(path)
    finally:
        shutil.rmtree(session)


@pytest.mark.parametrize("why", ["older than the process", "another plugin", "another url",
                                 "a zip given as a url", "another user", "only a staging folder",
                                 "no zip and no url", "a folder, not a zip"])
def test_a_session_folder_that_cannot_be_this_sessions_is_not_used(env, claude, monkeypatch, why):
    home, repo = env
    before = time.time()
    value = "kit" if why == "a folder, not a zip" else "kit.zip"
    claude(*([] if why == "no zip and no url" else ["--plugin-dir", value]), cwd=repo)
    folder = {"a zip given as a url": "inline-0-url-0-kit",
              "only a staging folder": "inline-0-kit.tmp"}.get(why, "inline-0-kit")
    _unpack(home, folder, at=before - 1 if why == "older than the process" else None)
    if why.startswith("another"):
        if why == "another user":
            uid = os.getuid()
            monkeypatch.setattr(os, "getuid", lambda: uid + 1)
        else:
            _unpack(home, "inline-1-other" if why == "another plugin" else "inline-1-url-0-kit",
                    name="other")
    _load(home, repo, "kit:demo")
    assert _nothing()


def test_a_time_just_before_the_start_is_within_the_slack(env, claude):
    home, repo = env
    child = claude("--plugin-dir", "kit.zip", cwd=repo)
    path = _unpack(home, at=SN._start_time(str(child.pid)) - 0.05)
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _unpacked_entry(path)


def test_a_staging_folder_and_other_folders_are_skipped(env, claude):
    home, repo = env
    claude("--plugin-dir", "kit.zip", cwd=repo)
    path = _unpack(home)
    _unpack(home, "inline-1-new.tmp", name="other")
    _unpack(home, "notes", name="other")
    (home / "cctmp" / "claude-plugin-session-gone").symlink_to(home / "gone")   # cannot be read
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _unpacked_entry(path)


@pytest.mark.parametrize("first", ["a", "b"])
def test_of_two_session_folders_the_one_unpacked_first_is_used(env, claude, first):
    home, repo = env
    claude("--plugin-dir", "kit.zip", "--plugin-dir", "more.zip", cwd=repo)
    now = time.time()
    paths = {}
    for session in ("a", "b"):
        # the oldest plugin of the first folder is older, its other one is the newest of all
        oldest, other = (10, 50) if session == first else (20, 30)
        paths[session] = _unpack(home, session=session, at=now + other)
        _unpack(home, "inline-1-more", session=session, name="more", at=now + oldest)
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _unpacked_entry(paths[first])


@pytest.mark.parametrize("second_has_it_only", [False, True])
def test_unpacked_plugins_are_looked_in_by_number(env, claude, second_has_it_only):
    home, repo = env
    claude("--plugin-dir", "a.zip", "--plugin-dir", "b.zip", cwd=repo)
    two = _unpack(home, "inline-2-b", skills=("else",) if second_has_it_only else ("demo",))
    ten = _unpack(home, "inline-10-a")
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == _unpacked_entry(ten if second_has_it_only else two)


@pytest.mark.parametrize("has_skill", [True, False])
def test_a_named_folder_comes_before_an_unpacked_plugin(env, tmp_path, claude, has_skill):
    home, repo = env
    named = _unlisted(tmp_path / "kit", skills=("demo",) if has_skill else ("else",))
    claude("--plugin-dir", tmp_path / "kit", "--plugin-dir", "kit.zip", cwd=repo)
    unpacked = _unpack(home)
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == (_entry(named) if has_skill else _unpacked_entry(unpacked))


@pytest.mark.parametrize("args", [["--plugin-dir", "kit.zip"], ["--plugin-url", "http://h/kit.zip"]])
@pytest.mark.parametrize("case", ["has the skill", "lacks the skill", "disabled"])
def test_a_zip_plugin_replaces_the_installed_one(env, claude, args, case):
    home, repo = env
    installed = _plugin(home) / "skills" / "demo" / "SKILL.md"
    claude(*args, cwd=repo)
    path = _unpack(home, "inline-0-url-0-kit" if args[0] == "--plugin-url" else "inline-0-kit",
                   skills=("else",) if case == "lacks the skill" else ("demo",))
    if case == "disabled":
        _write_json(home / ".claude" / "settings.json", {"enabledPlugins": {"kit@inline": False}})
    _load(home, repo, "kit:demo")
    assert _record("s-claude-1") == {"has the skill": _unpacked_entry(path),
                                     "lacks the skill": None,
                                     "disabled": _claude_entry(installed)}[case]


@pytest.mark.parametrize("text", ["v1", "v2"])
def test_a_new_process_that_unpacked_a_changed_text_is_announced_once(env, claude, monkeypatch,
                                                                      text):
    home, repo = env
    first = claude("--plugin-dir", "kit.zip", cwd=repo)
    old = _unpack(home)
    _load(home, repo, "kit:demo")
    first.communicate()
    shutil.rmtree(old.parents[3])                       # removed when the session ends
    claude("--plugin-dir", "kit.zip", cwd=repo)
    new = _unpack(home, session="b", text=text)
    line = (f"nw: the skill kit:demo changed since this session loaded it; read {new} again\n"
            if text == "v2" else "")
    assert _run(monkeypatch).stderr == line
    assert _run(monkeypatch).stderr == ""
    assert _record("s-claude-1") == _unpacked_entry(new, text=text)


@pytest.mark.parametrize("why", ["not given again", "not unpacked", "no CLAUDE_PID"])
def test_without_a_folder_for_the_plugin_the_entry_stays(env, claude, monkeypatch, why):
    home, repo = env
    first = claude("--plugin-dir", "kit.zip", cwd=repo)
    old = _unpack(home)
    _load(home, repo, "kit:demo")
    first.communicate()
    shutil.rmtree(old.parents[3])
    claude(*([] if why == "not given again" else ["--plugin-dir", "kit.zip"]), cwd=repo)
    if why != "not unpacked":
        _unpack(home, session="b", text="v2")
    if why == "no CLAUDE_PID":
        monkeypatch.delenv("CLAUDE_PID")
    result = _run(monkeypatch)
    assert result.exit_code == 0 and result.stderr == ""
    assert _record("s-claude-1") == _unpacked_entry(old)


@pytest.mark.parametrize("why", ["ended process", "not a number", "not unpacked", "sub-agent"])
def test_a_zip_skill_that_cannot_be_found_writes_nothing(env, claude, monkeypatch, capsys, why):
    home, repo = env
    child = claude("--plugin-dir", "kit.zip", cwd=repo)
    monkeypatch.setenv("CLAUDE_CODE_PLUGIN_DIRS", "kit.zip")
    if why != "not unpacked":
        _unpack(home)
    if why == "ended process":
        child.communicate()
    elif why == "not a number":
        monkeypatch.setenv("CLAUDE_PID", f"{child.pid}/../{child.pid}")
    over = {"agent_id": "sub-1"} if why == "sub-agent" else {}
    payload = _payload("claude_skill", home, repo, tool_input={"skill": "kit:demo"}, **over)
    assert _main(monkeypatch, capsys, ["claude"], json.dumps(payload)) == ""
    assert _nothing()


@pytest.mark.parametrize("agent,fixture,over,answer", [
    ("cursor", "cursor_prompt", {"prompt": "/kit:demo", "attachments": []}, {"continue": True}),
    ("pi", "pi_input", {"prompt": "/skill:kit:demo"}, None)])
def test_cursor_and_pi_do_not_look_in_unpacked_plugins(env, claude, monkeypatch, capsys, agent,
                                                       fixture, over, answer):
    home, repo = env
    claude("--plugin-dir", "kit.zip", cwd=repo)
    _unpack(home)
    out = _main(monkeypatch, capsys, [agent], json.dumps(_payload(fixture, home, repo, **over)))
    assert (json.loads(out) if out else None) == answer
    assert _nothing()
