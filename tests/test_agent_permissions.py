"""SPEC-0320: `nw skills install` merges the conductor/steward allow rules into the Claude Code
user settings. ALL tests use a tmp settings path — never the real ~/.claude/settings.json."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from click.testing import CliRunner

from nightwright import agent_permissions as AP
from nightwright.cli import cli

pytestmark = pytest.mark.fast


def _read(p):
    return json.loads(p.read_text())


SKILL, PROMPT = (entry for _event, entry in AP.SKILL_NOTE_ENTRIES)
NOTHING = {"added": [], "removed": [], "hook": False, "git_guard_hook": False,
           "question_guard_hook": False, "skill_note_hook": False}


def test_rules_cover_the_conductor_command_groups_and_addressed_forms():
    for group in ("queue", "mailbox", "campaign", "escalations", "idea", "spec"):
        assert f"Bash(nw {group} *)" in AP.ALLOW_RULES
        assert f"Bash(NW_MAILBOX_ADDR=* nw {group} *)" in AP.ALLOW_RULES
    assert len(set(AP.ALLOW_RULES)) == len(AP.ALLOW_RULES)
    assert not any(r.startswith(("Bash(gh", "Bash(git")) for r in AP.ALLOW_RULES)


def test_install_creates_a_missing_file(tmp_path):
    p = tmp_path / "sub" / "settings.json"
    added = AP.install(p)
    assert added == list(AP.ALLOW_RULES)
    assert _read(p) == {"permissions": {"allow": list(AP.ALLOW_RULES)},
                        "hooks": {"PreToolUse": [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY, SKILL],
                                  "Stop": [AP.QUESTION_GUARD_ENTRY],
                                  "UserPromptSubmit": [PROMPT]}}


def test_install_merges_and_keeps_everything_else(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"model": "opus", "hooks": {"Stop": []},
                             "permissions": {"allow": ["Bash(ls)", AP.ALLOW_RULES[0]],
                                             "deny": ["Read(.env)"]}}))
    p.chmod(0o600)
    added = AP.install(p)
    doc = _read(p)
    assert added == list(AP.ALLOW_RULES[1:])
    assert doc["model"] == "opus" and doc["hooks"] == {
        "Stop": [AP.QUESTION_GUARD_ENTRY],
        "PreToolUse": [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY, SKILL],
        "UserPromptSubmit": [PROMPT]}
    assert doc["permissions"]["deny"] == ["Read(.env)"]
    assert doc["permissions"]["allow"][:2] == ["Bash(ls)", AP.ALLOW_RULES[0]]
    assert doc["permissions"]["allow"].count(AP.ALLOW_RULES[0]) == 1
    assert (p.stat().st_mode & 0o777) == 0o600


def test_install_is_idempotent_and_leaves_file_untouched(tmp_path):
    p = tmp_path / "settings.json"
    AP.install(p)
    before = p.read_bytes()
    assert AP.install(p) == []
    assert AP.missing(p) == []
    assert p.read_bytes() == before


def test_invalid_json_is_refused_not_rewritten(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{not json")
    try:
        AP.install(p)
    except ValueError as e:
        assert "not valid JSON" in str(e)
    else:
        raise AssertionError("expected ValueError")
    assert p.read_text() == "{not json"


def test_cli_install_with_settings_writes_rules(tmp_path):
    dest, settings = tmp_path / "skills", tmp_path / "settings.json"
    r = CliRunner().invoke(cli, ["skills", "install", "--dest", str(dest),
                                 "--settings", str(settings)])
    assert r.exit_code == 0, r.output
    assert "allow rules" in r.output
    assert AP.missing(settings) == []
    r = CliRunner().invoke(cli, ["skills", "list", "--dest", str(dest), "--settings", str(settings)])
    assert r.exit_code == 0 and "allow rules  present" in r.output


def test_cli_install_with_dest_only_never_touches_settings(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(AP, "install", lambda *a, **k: calls.append(a) or [])
    monkeypatch.setattr(AP, "missing", lambda *a, **k: calls.append(a) or [])
    for args in (["skills", "install", "--dest", str(tmp_path / "s")],
                 ["skills", "list", "--dest", str(tmp_path / "s")]):
        r = CliRunner().invoke(cli, args)
        assert r.exit_code == 0, r.output
    assert calls == []


def test_cli_no_permissions_skips_rules(tmp_path):
    settings = tmp_path / "settings.json"
    r = CliRunner().invoke(cli, ["skills", "install", "--dest", str(tmp_path / "s"),
                                 "--settings", str(settings), "--no-permissions"])
    assert r.exit_code == 0, r.output
    assert not settings.exists()


# SPEC-0382: the conductor-guard PreToolUse hook
def test_hook_entry_is_the_askuserquestion_guard():
    assert AP.HOOK_ENTRY == {"matcher": "AskUserQuestion", "hooks": [
        {"type": "command", "command": "nw queue conductor-guard || true"}]}


def test_hook_installed_once_and_unrelated_hooks_kept(tmp_path):
    p = tmp_path / "settings.json"
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]}
    p.write_text(json.dumps({"hooks": {"PreToolUse": [other], "Stop": [{"hooks": []}]}}))
    assert AP.hook_missing(p)
    assert AP.sync(p)["hook"] is True
    doc = _read(p)
    assert doc["hooks"]["PreToolUse"] == [other, AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY, SKILL]
    assert doc["hooks"]["Stop"] == [{"hooks": []}, AP.QUESTION_GUARD_ENTRY]
    before = p.read_text()
    res = AP.sync(p)
    assert res == NOTHING
    assert p.read_text() == before and not AP.hook_missing(p)
    assert _read(p)["hooks"]["PreToolUse"].count(AP.HOOK_ENTRY) == 1


def test_null_hooks_value_is_treated_as_empty(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"hooks": None}))
    assert AP.sync(p)["hook"] is True
    assert _read(p)["hooks"] == {"PreToolUse": [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY, SKILL],
                                 "Stop": [AP.QUESTION_GUARD_ENTRY],
                                 "UserPromptSubmit": [PROMPT]}


def test_hook_added_when_rules_already_present(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"permissions": {"allow": list(AP.ALLOW_RULES)}}))
    res = AP.sync(p)
    assert res["added"] == [] and res["hook"] is True
    assert _read(p)["permissions"]["allow"] == list(AP.ALLOW_RULES)


def test_install_command_reports_hook_and_is_idempotent(tmp_path):
    p = tmp_path / "settings.json"
    args = ["skills", "install", "--dest", str(tmp_path / "d"), "--settings", str(p)]
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 0 and "conductor-guard hook" in r.output, r.output
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 0 and "up-to-date" in r.output
    assert _read(p)["hooks"]["PreToolUse"] == [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY, SKILL]


def test_malformed_hooks_value_is_an_error_not_a_rewrite(tmp_path):
    import pytest
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"hooks": {"PreToolUse": "x"}}))
    with pytest.raises(ValueError):
        AP.sync(p)
    assert _read(p) == {"hooks": {"PreToolUse": "x"}}


@pytest.mark.parametrize("bad", [[], "x", 0, False, ""])
def test_non_dict_hooks_value_is_an_error_not_a_rewrite(tmp_path, bad):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"hooks": bad}))
    with pytest.raises(ValueError):
        AP.sync(p)
    assert _read(p) == {"hooks": bad}


# SPEC-0550: the git-guard PreToolUse hook entry and `nw skills list`'s hooks line
def test_git_guard_entry_is_the_bash_matcher_with_the_exact_command():
    assert AP.GIT_GUARD_ENTRY == {"matcher": "Bash", "hooks": [
        {"type": "command", "command": "nw-conductor-git-guard || true"}]}


def test_git_guard_entry_added_once_beside_the_other_hooks(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"model": "opus", "hooks": {"PreToolUse": [AP.HOOK_ENTRY]}}))
    assert AP.git_guard_hook_missing(p) and not AP.hook_missing(p)
    res = AP.sync(p)
    assert res["git_guard_hook"] is True and res["hook"] is False
    assert set(res) == set(NOTHING)
    doc = _read(p)
    assert doc["model"] == "opus"
    assert doc["hooks"]["PreToolUse"] == [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY, SKILL]
    before = p.read_text()
    res = AP.sync(p)
    assert res == NOTHING
    assert p.read_text() == before and not AP.git_guard_hook_missing(p)


def test_skills_install_reports_the_git_guard_hook(tmp_path):
    p = tmp_path / "settings.json"
    args = ["skills", "install", "--dest", str(tmp_path / "d"), "--settings", str(p)]
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 0 and "conductor-git-guard hook" in r.output, r.output


@pytest.mark.parametrize("hooks,stop,line", [
    ([], [], "hooks  5 missing (run nw skills install)"),
    ([AP.HOOK_ENTRY], [AP.QUESTION_GUARD_ENTRY], "hooks  3 missing (run nw skills install)"),
    ([AP.GIT_GUARD_ENTRY], [AP.QUESTION_GUARD_ENTRY], "hooks  3 missing (run nw skills install)"),
    ([AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY], [], "hooks  3 missing (run nw skills install)"),
    ([AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY], [AP.QUESTION_GUARD_ENTRY],
     "hooks  2 missing (run nw skills install)")])
def test_skills_list_reports_the_hooks_line(tmp_path, hooks, stop, line):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"hooks": {"PreToolUse": hooks, "Stop": stop}}))
    r = CliRunner().invoke(cli, ["skills", "list", "--dest", str(tmp_path / "d"),
                                 "--settings", str(p)])
    assert r.exit_code == 0, r.output
    assert line in r.output.splitlines(), r.output


def test_git_guard_executable_resolves_on_the_given_path(tmp_path, monkeypatch):
    monkeypatch.undo()          # the autouse fixture fakes it; test the real lookup
    exe = tmp_path / "bin" / AP.GIT_GUARD_EXECUTABLE
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    assert AP.git_guard_executable({"PATH": str(exe.parent)}) == str(exe)
    assert AP.git_guard_executable({"PATH": str(tmp_path)}) is None


# SPEC-0828: the question-guard `Stop` hook
def test_question_guard_entry_has_no_matcher_and_the_exact_command():
    assert AP.QUESTION_GUARD_ENTRY == {"hooks": [
        {"type": "command", "command": "nw-question-guard || true"}]}


def test_the_stop_entry_is_added_once_and_existing_entries_are_kept(tmp_path):
    p = tmp_path / "settings.json"
    other = {"hooks": [{"type": "command", "command": "echo bye"}]}
    p.write_text(json.dumps({"hooks": {"Stop": [other]}}))
    assert AP.question_guard_hook_missing(p)
    assert AP.sync(p)["question_guard_hook"] is True
    assert _read(p)["hooks"]["Stop"] == [other, AP.QUESTION_GUARD_ENTRY]
    before = p.read_bytes()
    assert AP.sync(p)["question_guard_hook"] is False
    assert p.read_bytes() == before and not AP.question_guard_hook_missing(p)


def test_only_the_stop_hook_missing_is_still_installed(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"permissions": {"allow": list(AP.ALLOW_RULES)},
                             "hooks": {"PreToolUse": [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY, SKILL],
                                       "UserPromptSubmit": [PROMPT]}}))
    res = AP.sync(p)
    assert res == {**NOTHING, "question_guard_hook": True}
    assert _read(p)["hooks"]["Stop"] == [AP.QUESTION_GUARD_ENTRY]


def test_a_guard_command_under_pretooluse_does_not_count_as_the_stop_hook(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"hooks": {"PreToolUse": [AP.QUESTION_GUARD_ENTRY]}}))
    assert AP.question_guard_hook_missing(p)


@pytest.mark.parametrize("bad", ["x", {}, 0, None])
def test_a_stop_value_that_is_no_list_is_an_error_not_a_rewrite(tmp_path, bad):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"hooks": {"Stop": bad}}))
    with pytest.raises(ValueError, match="hooks.Stop must be a list"):
        AP.sync(p)
    assert _read(p) == {"hooks": {"Stop": bad}}


@pytest.mark.parametrize("found", [None, "/bin/nw-question-guard"])
def test_skills_install_warns_when_the_guard_is_not_on_path(tmp_path, monkeypatch, found):
    monkeypatch.setattr(AP, "question_guard_executable", lambda env=None: found)
    p = tmp_path / "settings.json"
    args = ["skills", "install", "--dest", str(tmp_path / "d"), "--settings", str(p)]
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 0 and "question-guard hook" in r.output, r.output
    assert ("nw-question-guard is not on PATH" in " ".join(r.output.split())) is (found is None)


def test_question_guard_executable_resolves_on_the_given_path(tmp_path, monkeypatch):
    monkeypatch.undo()          # the autouse fixture fakes `which`
    exe = tmp_path / "bin" / AP.QUESTION_GUARD_EXECUTABLE
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    assert AP.question_guard_executable({"PATH": str(exe.parent)}) == str(exe)
    assert AP.question_guard_executable({"PATH": str(tmp_path)}) is None


# SPEC-0830: the skill-note entries for Claude Code and Cursor, and the Pi extension
def test_skill_note_entries_for_claude():
    command = [{"type": "command", "command": "nw-skill-note claude || true"}]
    assert AP.SKILL_NOTE_ENTRIES == (("PreToolUse", {"matcher": "Skill", "hooks": command}),
                                     ("UserPromptSubmit", {"hooks": command}))


def test_skill_note_entries_added_once_and_prompt_hooks_kept(tmp_path):
    p = tmp_path / "settings.json"
    other = {"hooks": [{"type": "command", "command": "echo hi"}]}
    p.write_text(json.dumps({"hooks": {"UserPromptSubmit": [other]}}))
    assert AP.skill_note_hooks_missing(p) == 2
    assert AP.sync(p)["skill_note_hook"] is True
    assert _read(p)["hooks"]["UserPromptSubmit"] == [other, PROMPT]
    before = p.read_bytes()
    assert AP.sync(p) == NOTHING and p.read_bytes() == before
    assert AP.skill_note_hooks_missing(p) == 0


def test_one_present_skill_note_entry_adds_only_the_other(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"hooks": {"UserPromptSubmit": [PROMPT]}}))
    assert AP.skill_note_hooks_missing(p) == 1
    AP.sync(p)
    assert _read(p)["hooks"]["UserPromptSubmit"] == [PROMPT]
    assert _read(p)["hooks"]["PreToolUse"].count(SKILL) == 1


def test_non_list_prompt_hooks_are_an_error_not_a_rewrite(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"hooks": {"UserPromptSubmit": "x"}}))
    with pytest.raises(ValueError, match="UserPromptSubmit"):
        AP.sync(p)
    assert _read(p) == {"hooks": {"UserPromptSubmit": "x"}}


CURSOR_ENTRY = {"command": "nw-skill-note cursor || true"}


def test_cursor_hooks_created_once(tmp_path):
    assert AP.cursor_hooks_missing(tmp_path) == 2
    assert AP.cursor_sync(tmp_path) is True
    p = tmp_path / "hooks.json"
    assert _read(p) == {"version": 1, "hooks": {"beforeReadFile": [CURSOR_ENTRY],
                                                "beforeSubmitPrompt": [CURSOR_ENTRY]}}
    before = p.read_bytes()
    assert AP.cursor_sync(tmp_path) is False and p.read_bytes() == before
    assert AP.cursor_hooks_missing(tmp_path) == 0


def test_a_linked_cursor_file_stays_a_link(tmp_path):
    target = tmp_path / "dotfiles" / "hooks.json"
    target.parent.mkdir()
    target.write_text('{"version": 1, "hooks": {}}')
    folder = tmp_path / "cursor"
    folder.mkdir()
    (folder / "hooks.json").symlink_to(target)
    assert AP.cursor_sync(folder) is True
    assert (folder / "hooks.json").is_symlink()
    assert _read(target)["hooks"]["beforeReadFile"] == [CURSOR_ENTRY]


def test_skill_note_executable_resolves_on_the_given_path(tmp_path):
    exe = tmp_path / "bin" / "nw-skill-note"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    assert AP.skill_note_executable({"PATH": str(exe.parent)}) == str(exe)
    assert AP.skill_note_executable({"PATH": str(tmp_path)}) is None


def test_cursor_hooks_keep_other_entries(tmp_path):
    p = tmp_path / "hooks.json"
    start, mine = [{"command": "bash x.sh"}], {"command": "guard"}
    p.write_text(json.dumps({"version": 1, "hooks": {"sessionStart": start,
                                                     "beforeReadFile": [mine]}}))
    AP.cursor_sync(tmp_path)
    assert _read(p)["hooks"] == {"sessionStart": start, "beforeReadFile": [mine, CURSOR_ENTRY],
                                 "beforeSubmitPrompt": [CURSOR_ENTRY]}


@pytest.mark.parametrize("text", [
    "{not json", "[]", '{"version": 2}', '{"hooks": []}', '{"hooks": null}',
    '{"hooks": {"beforeReadFile": {}}}', '{"hooks": {"beforeSubmitPrompt": "x"}}'])
def test_malformed_cursor_file_is_refused_not_rewritten(tmp_path, text):
    p = tmp_path / "hooks.json"
    p.write_text(text)
    with pytest.raises(ValueError):
        AP.cursor_sync(tmp_path)
    with pytest.raises(ValueError):
        AP.cursor_hooks_missing(tmp_path)
    assert p.read_text() == text


def test_pi_extension_written_once(tmp_path):
    assert AP.pi_extension_missing(tmp_path) == 1
    assert AP.pi_sync(tmp_path) is True
    p = tmp_path / "extensions" / "nw-skill-note.ts"
    text = p.read_text()
    assert text.startswith(AP.PI_MARKER)
    assert 'spawn("nw-skill-note", ["pi"]' in text
    assert 'pi.on("tool_call"' in text and 'pi.on("input"' in text
    assert AP.pi_sync(tmp_path) is False and AP.pi_extension_missing(tmp_path) == 0


def test_outdated_pi_extension_is_missing_and_replaced(tmp_path):
    AP.pi_sync(tmp_path)
    p = tmp_path / "extensions" / "nw-skill-note.ts"
    current = p.read_text()
    p.write_text(AP.PI_MARKER + " old\n")
    assert AP.pi_extension_missing(tmp_path) == 1
    assert AP.pi_sync(tmp_path) is True and p.read_text() == current


def test_foreign_pi_extension_is_refused_unless_forced(tmp_path):
    p = tmp_path / "extensions" / "nw-skill-note.ts"
    p.parent.mkdir()
    p.write_text("// mine\n")
    with pytest.raises(ValueError, match="--force"):
        AP.pi_sync(tmp_path)
    assert p.read_text() == "// mine\n"
    assert AP.pi_sync(tmp_path, force=True) is True
    assert p.read_text().startswith(AP.PI_MARKER)


def _node_strips_types() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    version = subprocess.run([node, "--version"], capture_output=True, text=True).stdout
    major, minor = version.strip().lstrip("v").split(".")[:2]
    return (int(major), int(minor)) >= (22, 6)


# loads the extension with a fake `pi`, fires the events and reports what escaped a handler
_DRIVE = """
import extension from "./extension.mts";
const commands = [
  { name: "skill:pdf-tools", source: "skill", sourceInfo: { path: "/p/pdf-tools/SKILL.md" } },
  { name: "skill:notes", source: "skill", sourceInfo: { path: "/p/notes.md" } },
  { name: "deploy", source: "extension", sourceInfo: { path: "/p/deploy.ts" } },
  { name: "review", source: "prompt", sourceInfo: { path: "/p/review.md" } },
];
const handlers = {};
const pi = { on: (name, handler) => { handlers[name] = handler; } };
if (process.argv[2] === "lists") pi.getCommands = () => commands;
if (process.argv[2] === "throws") pi.getCommands = () => { throw new Error("no commands"); };
extension(pi);
const ctx = { cwd: "/work", sessionManager: { getSessionId: () => "s-pi-1" } };
await handlers.tool_call({ toolName: "read", input: { path: "/p/notes.md" } }, ctx);
await handlers.tool_call({ toolName: "bash", input: { command: "ls" } }, ctx);
await handlers.input({ text: "/skill:pdf-tools now" }, ctx);
await handlers.input({ text: "hello" }, ctx);
"""


@pytest.mark.skipif(not _node_strips_types(), reason="needs node 22.6 or later")
@pytest.mark.parametrize("commands", ["lists", "throws", "missing"])
def test_pi_extension_sends_the_loaded_skills(tmp_path, commands):
    source = Path(AP.__file__).with_name("skill_note_pi.ts")
    (tmp_path / "extension.mts").write_text(source.read_text())
    (tmp_path / "drive.mjs").write_text(_DRIVE)
    hook = tmp_path / "bin" / "nw-skill-note"
    hook.parent.mkdir()
    hook.write_text('#!/bin/sh\ncat >> "$SENT"\necho >> "$SENT"\n')
    hook.chmod(0o755)
    sent = tmp_path / "sent"
    env = {**os.environ, "SENT": str(sent),
           "PATH": f"{hook.parent}{os.pathsep}{os.environ['PATH']}"}
    proc = subprocess.run(["node", "--experimental-strip-types", "drive.mjs", commands],
                          cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr        # no error left a handler
    skills = ({"skills": {"pdf-tools": "/p/pdf-tools/SKILL.md", "notes": "/p/notes.md"}}
              if commands == "lists" else {})
    base = {"session_id": "s-pi-1", "cwd": "/work"}
    assert [json.loads(line) for line in sent.read_text().splitlines()] == [
        {**base, "path": "/p/notes.md", **skills},
        {**base, "prompt": "/skill:pdf-tools now", **skills}]
