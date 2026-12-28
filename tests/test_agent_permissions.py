"""SPEC-0320: `nw skills install` merges the conductor/steward allow rules into the Claude Code
user settings. ALL tests use a tmp settings path — never the real ~/.claude/settings.json."""
import json

import pytest

from click.testing import CliRunner

from nightwright import agent_permissions as AP
from nightwright.cli import cli

pytestmark = pytest.mark.fast


def _read(p):
    return json.loads(p.read_text())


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
                        "hooks": {"PreToolUse": [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY],
                                  "Stop": [AP.QUESTION_GUARD_ENTRY]}}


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
        "Stop": [AP.QUESTION_GUARD_ENTRY], "PreToolUse": [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY]}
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
    assert doc["hooks"]["PreToolUse"] == [other, AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY]
    assert doc["hooks"]["Stop"] == [{"hooks": []}, AP.QUESTION_GUARD_ENTRY]
    before = p.read_text()
    res = AP.sync(p)
    assert res == {"added": [], "removed": [], "hook": False, "git_guard_hook": False,
                   "question_guard_hook": False}
    assert p.read_text() == before and not AP.hook_missing(p)
    assert _read(p)["hooks"]["PreToolUse"].count(AP.HOOK_ENTRY) == 1


def test_null_hooks_value_is_treated_as_empty(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"hooks": None}))
    assert AP.sync(p)["hook"] is True
    assert _read(p)["hooks"] == {"PreToolUse": [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY],
                                 "Stop": [AP.QUESTION_GUARD_ENTRY]}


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
    assert _read(p)["hooks"]["PreToolUse"] == [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY]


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
    assert set(res) == {"added", "removed", "hook", "git_guard_hook", "question_guard_hook"}
    doc = _read(p)
    assert doc["model"] == "opus"
    assert doc["hooks"]["PreToolUse"] == [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY]
    before = p.read_text()
    res = AP.sync(p)
    assert res == {"added": [], "removed": [], "hook": False, "git_guard_hook": False,
                   "question_guard_hook": False}
    assert p.read_text() == before and not AP.git_guard_hook_missing(p)


def test_skills_install_reports_the_git_guard_hook(tmp_path):
    p = tmp_path / "settings.json"
    args = ["skills", "install", "--dest", str(tmp_path / "d"), "--settings", str(p)]
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 0 and "conductor-git-guard hook" in r.output, r.output


@pytest.mark.parametrize("hooks,stop,line", [
    ([], [], "hooks  3 missing (run nw skills install)"),
    ([AP.HOOK_ENTRY], [AP.QUESTION_GUARD_ENTRY], "hooks  1 missing (run nw skills install)"),
    ([AP.GIT_GUARD_ENTRY], [AP.QUESTION_GUARD_ENTRY], "hooks  1 missing (run nw skills install)"),
    ([AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY], [], "hooks  1 missing (run nw skills install)"),
    ([AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY], [AP.QUESTION_GUARD_ENTRY], "hooks  present")])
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
                             "hooks": {"PreToolUse": [AP.HOOK_ENTRY, AP.GIT_GUARD_ENTRY]}}))
    res = AP.sync(p)
    assert res == {"added": [], "removed": [], "hook": False, "git_guard_hook": False,
                   "question_guard_hook": True}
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
