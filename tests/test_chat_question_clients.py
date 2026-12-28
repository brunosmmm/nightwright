"""SPEC-0838: the chat question check in Cursor and Pi sessions."""
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from test_chat_question import (FIXTURES, STEWARD, commands, env, file, guard,  # noqa: F401
                                nw, payload, quoted)
from nightwright import agent_permissions as AP
from nightwright.agentic import chat_question_guard as G
from nightwright.agentic import escalations as ESC
from nightwright.cli import cli
from nightwright.config import load_config

pytestmark = pytest.mark.fast

CURSOR_SID = "7a2e0c41-0838-4f19-8b7d-3c5e9a1d2f60"
PI_SID = "019b2c7e-0838-7d31-a5f0-6e1c9d4b2a77"
QUESTION = "Should I merge the branch now, or wait until you have looked at it?"


@pytest.fixture(autouse=True)
def _own_places(tmp_path, monkeypatch):
    """No test here sees the real home, Pi dir or chat session."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for key in ("PI_CODING_AGENT_DIR", "CURSOR_CONVERSATION_ID", "PI_SESSION_ID",
                "CLAUDE_CODE_SESSION_ID", "CLAUDECODE"):
        monkeypatch.delenv(key, raising=False)
    settings = tmp_path / "home" / ".claude" / "settings.json"
    monkeypatch.setattr(AP, "default_settings_path", lambda: settings)


# ---- the Cursor path -------------------------------------------------------------------------

@pytest.fixture
def transcript(tmp_path):
    path = tmp_path / "transcript.jsonl"
    shutil.copy(FIXTURES / "cursor_transcript.jsonl", path)
    return path


def cursor_payload(repo, transcript, **over):
    doc = json.loads((FIXTURES / "cursor_stop.json").read_text(encoding="utf-8"))
    return {**doc, "workspace_roots": [str(repo)], "transcript_path": str(transcript), **over}


def cursor(monkeypatch, capsys, doc) -> str | None:
    """The follow-up message for Cursor's `doc`, None for no output at all."""
    monkeypatch.setattr(sys, "argv", ["nw-question-guard", "--client", "cursor"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(doc)))
    capsys.readouterr()
    G.main()
    out = capsys.readouterr()
    assert out.err == ""
    if not out.out:
        return None
    said = json.loads(out.out)
    assert set(said) == {"followup_message"}
    return said["followup_message"]


def test_a_completed_cursor_turn_with_a_question_is_followed_up(env, transcript, monkeypatch,
                                                                capsys):
    reason = cursor(monkeypatch, capsys, cursor_payload(env, transcript))
    assert quoted(reason) == [QUESTION]
    assert commands(reason)["file"].startswith(f"nw queue escalate --from {STEWARD} --question")


def test_the_first_workspace_root_of_a_registered_project_counts(env, transcript, tmp_path,
                                                                 monkeypatch, capsys):
    doc = cursor_payload(env, transcript,
                         workspace_roots=[str(tmp_path / "nowhere"), str(tmp_path), str(env)])
    assert f"--from {STEWARD}" in cursor(monkeypatch, capsys, doc)


@pytest.mark.parametrize("over", [
    {"status": "aborted"}, {"status": "error"}, {"loop_count": 1}, {"loop_count": None},
    {"transcript_path": None}, {"transcript_path": ""},
    {"transcript_path": "/nonexistent/t.jsonl"}, {"workspace_roots": []},
    {"workspace_roots": None}, {"hook_event_name": "afterAgentResponse"},
    {"conversation_id": None}, {"conversation_id": "../escape"}])
def test_a_cursor_payload_that_is_not_a_finished_chat_turn_is_silent(
        env, transcript, monkeypatch, capsys, over):
    assert cursor(monkeypatch, capsys, cursor_payload(env, transcript, **over)) is None
    assert cursor(monkeypatch, capsys, cursor_payload(env, transcript))     # else it speaks


def test_a_cursor_payload_without_a_transcript_path_is_silent(env, transcript, monkeypatch,
                                                              capsys):
    doc = cursor_payload(env, transcript)
    del doc["transcript_path"]
    # a message in the payload is not Cursor's shape and is not read in its place
    doc["last_assistant_message"] = QUESTION
    assert cursor(monkeypatch, capsys, doc) is None


def test_workspace_roots_outside_every_registered_project_are_silent(
        env, transcript, tmp_path, monkeypatch, capsys):
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True, capture_output=True)
    doc = cursor_payload(env, transcript, workspace_roots=[str(other), str(tmp_path / "gone")])
    assert cursor(monkeypatch, capsys, doc) is None


@pytest.mark.parametrize("key,value", [
    ("NW_PERSONA", "implementer"), ("NW_PERSONA_RUN", "1"), ("NW_CAMPAIGN", "IDEA-1-x"),
    ("NW_RUN_ID", "001"), ("CLAUDE_CODE_ENTRYPOINT", "sdk-py"),
    ("NW_MAILBOX_ADDR", "conductor")])
def test_cursor_agent_runs_and_the_conductor_address_are_silent(
        env, transcript, monkeypatch, capsys, key, value):
    monkeypatch.setenv(key, value)
    assert cursor(monkeypatch, capsys, cursor_payload(env, transcript)) is None


def test_a_cursor_conversation_registered_as_the_conductor_is_silent(env, transcript,
                                                                     monkeypatch, capsys):
    registry = Path(os.environ["NW_DATA_DIR"]) / "agentic" / "conductor" / "sessions.jsonl"
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps({"session_id": CURSOR_SID, "reader": "conductor"}) + "\n")
    assert cursor(monkeypatch, capsys, cursor_payload(env, transcript)) is None


def test_a_cursor_sentence_is_flagged_once_per_session(env, transcript, monkeypatch, capsys):
    doc = cursor_payload(env, transcript)
    assert cursor(monkeypatch, capsys, doc)
    assert cursor(monkeypatch, capsys, doc) is None
    assert cursor(monkeypatch, capsys, {**doc, "conversation_id": "another"})


def test_a_question_an_open_record_covers_is_silent_in_cursor(env, transcript, monkeypatch,
                                                              capsys):
    monkeypatch.setenv("CURSOR_CONVERSATION_ID", CURSOR_SID)
    file("Merge the branch now, or wait until it was looked at?")
    assert cursor(monkeypatch, capsys, cursor_payload(env, transcript)) is None


def test_a_transcript_line_with_another_type_is_not_cursors_assistant_line(tmp_path):
    path = tmp_path / "t.jsonl"
    text = lambda t: {"content": [{"type": "text", "text": t}]}     # noqa: E731
    path.write_text("\n".join(json.dumps(r) for r in [
        {"role": "assistant", "message": text("kept")},
        {"type": "system", "role": "assistant", "message": text("typed")},
        {"role": "user", "message": text("asked")}]) + "\n")
    assert G._transcript_text(path) == "kept"


# ---- Claude Code's call ----------------------------------------------------------------------

def test_a_claude_hook_that_cursor_loads_says_nothing(env, monkeypatch, capsys):
    doc = payload(env)
    assert guard(monkeypatch, capsys, {**doc, "cursor_version": "2026.11.22"}) is None
    assert quoted(guard(monkeypatch, capsys, doc)) == [QUESTION]


# ---- which session filed it ------------------------------------------------------------------

@pytest.mark.parametrize("var", ["CURSOR_CONVERSATION_ID", "PI_SESSION_ID"])
def test_a_filed_and_a_joined_record_hold_the_session(env, monkeypatch, var):
    monkeypatch.setenv(var, "one")
    assert file("Ship it?", idea="IDEA-7")["sessions"] == ["one"]
    monkeypatch.setenv(var, "two")
    joined = file("Ship it?", idea="IDEA-7")
    assert joined["existing"] and joined["sessions"] == ["one", "two"]
    assert ESC.read(load_config(), joined["id"])["sessions"] == ["one", "two"]


def test_every_set_session_variable_is_kept_once(env, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "claude")
    monkeypatch.setenv("CURSOR_CONVERSATION_ID", "shared")
    monkeypatch.setenv("PI_SESSION_ID", "shared")
    assert file("Ship it?", idea="IDEA-7")["sessions"] == ["claude", "shared"]
    monkeypatch.setenv("PI_SESSION_ID", "pi")
    assert file("Ship it?", idea="IDEA-7")["sessions"] == ["claude", "shared", "pi"]


@pytest.mark.parametrize("var,sid", [("CURSOR_CONVERSATION_ID", CURSOR_SID),
                                     ("PI_SESSION_ID", PI_SID)])
def test_the_printed_close_and_applied_commands_close_the_record(env, transcript, monkeypatch,
                                                                 capsys, var, sid):
    monkeypatch.setenv(var, sid)
    if var == "PI_SESSION_ID":
        reason = guard(monkeypatch, capsys, payload(env, session_id=sid))
    else:
        reason = cursor(monkeypatch, capsys, cursor_payload(env, transcript))
    cmds = commands(reason)
    nw(cmds["file"], text="Merge the branch now, or wait?")
    [rec] = ESC.list_all(load_config(), "open")
    assert rec["sessions"] == [sid]
    nw(cmds["answer"], id=rec["id"], text="Merge it.", said="yes, merge")
    assert ESC.read(load_config(), rec["id"])["status"] == "answered"
    nw(cmds["applied"], id=rec["id"], text="Merged.")
    done = ESC.read(load_config(), rec["id"])
    assert (done["status"], done["apply"]["result"]) == ("answered", "Merged.")


# ---- install and list ------------------------------------------------------------------------

ENTRY = {"command": "nw-question-guard --client cursor || true"}


def nws(*args):
    r = CliRunner().invoke(cli, ["skills", *args])
    return r, " ".join(r.output.split())


def places(tmp_path):
    home = tmp_path / "home"
    return (home / ".cursor" / "hooks.json",
            home / ".pi" / "agent" / "extensions" / "nw-question-guard.js")


@pytest.fixture
def clients(tmp_path):
    (tmp_path / "home" / ".cursor").mkdir()
    (tmp_path / "home" / ".pi" / "agent").mkdir(parents=True)
    return places(tmp_path)

# SPEC-0830's entries, which the same install merges into the same hooks.json
SKILL_NOTES = {event: [{"command": AP.CURSOR_COMMAND}] for event in AP.CURSOR_EVENTS}


def hooks_line(text):
    return text.partition("hooks ")[2].strip()


def test_install_sets_up_both_clients_and_list_reports_them(tmp_path, clients):
    hooks, extension = clients
    hooks.write_text(json.dumps({"version": 1, "other": True, "hooks": {
        "stop": [{"command": "mine"}], "beforeShellExecution": [{"command": "theirs"}]}}))
    r, text = nws("list")
    assert r.exit_code == 0 and hooks_line(text).startswith("10 missing"), r.output  # 5 + 3 + 2
    r, text = nws("install")
    assert r.exit_code == 0, r.output
    assert "Cursor stop hook added to" in text and "Pi question extension added to" in text
    assert json.loads(hooks.read_text()) == {"version": 1, "other": True, "hooks": {
        "stop": [{"command": "mine"}, ENTRY], "beforeShellExecution": [{"command": "theirs"}],
        **SKILL_NOTES}}
    assert extension.read_bytes() == AP.PI_EXTENSION_SOURCE.read_bytes()
    r, text = nws("list")
    assert hooks_line(text) == "present", r.output
    before = hooks.read_bytes()
    r, text = nws("install")
    assert "Cursor stop hook up-to-date" in text and "Pi question extension up-to-date" in text
    assert hooks.read_bytes() == before


def test_an_absent_hooks_file_is_created_with_a_version(clients):
    hooks, _ = clients
    assert nws("install")[0].exit_code == 0
    assert json.loads(hooks.read_text()) == {"version": 1, "hooks": {"stop": [ENTRY],
                                                          **SKILL_NOTES}}


def test_a_differing_pi_extension_counts_as_missing_and_is_replaced(clients):
    _, extension = clients
    assert nws("install")[0].exit_code == 0
    extension.write_text("// old\n")
    assert hooks_line(nws("list")[1]).startswith("1 missing")
    assert "Pi question extension added to" in nws("install")[1]
    assert extension.read_bytes() == AP.PI_EXTENSION_SOURCE.read_bytes()


def test_the_pi_agent_dir_variable_names_the_target(tmp_path, monkeypatch):
    agent = tmp_path / "pi-agent"
    agent.mkdir()
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent))
    assert nws("install")[0].exit_code == 0
    assert (agent / "extensions" / "nw-question-guard.js").is_file()
    assert not (tmp_path / "home" / ".pi").exists()


def test_an_absent_client_gets_nothing(tmp_path):
    r, text = nws("install")
    assert r.exit_code == 0 and "Cursor stop" not in text, r.output   # SPEC-0830 says "not found"
    assert "Pi question" not in text, r.output
    assert not (tmp_path / "home" / ".cursor").exists()
    assert not (tmp_path / "home" / ".pi").exists()
    assert hooks_line(nws("list")[1]).startswith("present Cursor not found")


def test_each_option_writes_its_target_when_the_client_is_absent(tmp_path):
    hooks, directory = tmp_path / "c" / "hooks.json", tmp_path / "p" / "extensions"
    options = ["--dest", str(tmp_path / "d"), "--cursor-hooks", str(hooks),
               "--pi-extensions", str(directory)]
    r, text = nws("list", *options)
    assert r.exit_code == 0 and hooks_line(text).startswith("2 missing"), r.output
    assert "allow rules" not in text
    assert nws("install", *options)[0].exit_code == 0
    assert json.loads(hooks.read_text())["hooks"]["stop"] == [ENTRY]
    assert (directory / "nw-question-guard.js").is_file()
    assert hooks_line(nws("list", *options)[1]) == "present"


@pytest.mark.parametrize("option", ["--dest", "--settings"])
def test_an_install_elsewhere_leaves_the_real_clients_alone(tmp_path, clients, option):
    hooks, extension = clients
    args = [option, str(tmp_path / "elsewhere")]
    r, text = nws("install", *args)
    assert r.exit_code == 0 and "Cursor" not in text and "Pi question" not in text, r.output
    assert not hooks.exists() and not extension.exists()
    r, text = nws("list", *args)
    assert r.exit_code == 0, r.output
    if option == "--settings":      # only Claude Code's three hooks, all now installed
        assert hooks_line(text) == "present"
    else:
        assert "hooks" not in text


def test_an_option_touches_only_its_own_client_in_an_install_elsewhere(tmp_path, clients):
    hooks, extension = clients
    mine = tmp_path / "mine.json"
    r, _ = nws("install", "--dest", str(tmp_path / "d"), "--cursor-hooks", str(mine))
    assert r.exit_code == 0 and mine.is_file(), r.output
    assert not hooks.exists() and not extension.exists()


def test_no_permissions_writes_no_cursor_or_pi_file(tmp_path, clients):
    hooks, extension = clients
    mine, directory = tmp_path / "mine.json", tmp_path / "ext"
    for extra in ([], ["--cursor-hooks", str(mine), "--pi-extensions", str(directory)]):
        r, _ = nws("install", "--no-permissions", *extra)
        assert r.exit_code == 0, r.output
    assert not any(p.exists() for p in (hooks, extension, mine, directory))


@pytest.mark.parametrize("content", [
    b"{not json,,\n", b"", b"\xff\xfe", b"[]", b'{"hooks": []}', b'{"hooks": null}',
    b'{"version": 1, "hooks": {"stop": {}}}'])
def test_a_bad_hooks_file_is_reported_and_left_byte_for_byte(clients, content):
    hooks, extension = clients
    hooks.write_bytes(content)
    r, text = nws("install")
    assert r.exit_code != 0 and "left as it is" in text.replace("\n", " "), r.output
    assert hooks.read_bytes() == content
    assert extension.is_file()                      # Pi is still set up
    r, _ = nws("list")
    assert r.exit_code != 0 and "left as it is" in " ".join(r.output.split())


def test_a_target_that_cannot_be_written_or_read_is_reported(tmp_path, clients):
    hooks, _ = clients
    hooks.mkdir()                                       # reading it raises OSError
    blocker = tmp_path / "file"
    blocker.write_text("x")
    for args in (["install", "--pi-extensions", str(blocker / "ext")], ["list"]):
        r, text = nws(*args)
        assert r.exit_code == 1 and "Error:" in text, r.output      # no traceback
        assert isinstance(r.exception, SystemExit), r.exception


def test_an_existing_hooks_file_keeps_its_mode_and_no_temp_file_stays(clients):
    hooks, _ = clients
    hooks.write_text('{"version": 1}')
    hooks.chmod(0o640)
    assert nws("install")[0].exit_code == 0
    assert hooks.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in hooks.parent.iterdir()] == ["hooks.json"]


@pytest.mark.parametrize("found", [None, "/bin/nw-question-guard"])
def test_install_warns_when_the_command_is_not_on_the_path(tmp_path, monkeypatch, found):
    monkeypatch.setattr(AP, "question_guard_executable", lambda env=None: found)
    r, text = nws("install", "--dest", str(tmp_path / "d"),
                  "--pi-extensions", str(tmp_path / "ext"))
    assert r.exit_code == 0, r.output
    assert ("nw-question-guard is not on PATH" in text) is (found is None)


# ---- the Pi extension, under node ------------------------------------------------------------

DRIVER = """
import ext from %(module)s;

const spec = JSON.parse(process.argv[2]);
const handlers = {};
ext({ on: (name, handler) => { handlers[name] = handler; } });
const entries = [
  { type: "message", message: { role: "user", content: "go" } },
  ...(spec.text === null ? [] : [{ type: "message", message: { role: "assistant",
    content: [{ type: "thinking", thinking: "hm" }, { type: "text", text: spec.text }] } }]),
  { type: "custom_message", customType: "other", content: "x" },
];
const ctx = { mode: spec.mode, cwd: "/work", sessionManager: {
  getBranch: () => entries, getSessionId: () => "pi-session" } };
const results = [];
for (const step of spec.steps) {
  if (step === "settled") await handlers.agent_settled({}, ctx);
  else results.push((await handlers.agent_before_settle(
    { entries: [{ type: "custom", customType: "earlier" }] }, ctx)) ?? null);
}
console.log(JSON.stringify(results));
"""

STUB = """#!%(python)s
import json, sys, time
payload = json.loads(sys.stdin.read())
with open(%(log)r, "a") as f:
    f.write(json.dumps([sys.argv[1:], payload]) + "\\n")
%(body)s
"""
BLOCK = 'print(json.dumps({"decision": "block", "reason": "file it"}))'


@pytest.fixture
def pi(tmp_path):
    """Run the extension with a stub `nw-question-guard` whose body is `body` (None: no command).
    Returns (handler results, the calls the stub got)."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    module = tmp_path / "ext.mjs"
    shutil.copy(AP.PI_EXTENSION_SOURCE, module)
    driver = tmp_path / "driver.mjs"
    driver.write_text(DRIVER % {"module": json.dumps(module.as_uri())})
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.jsonl"

    def run(body=BLOCK, *, mode="tui", text="Should I merge?", steps=("end",)):
        if body is not None:
            stub = bin_dir / "nw-question-guard"
            stub.write_text(STUB % {"python": sys.executable, "log": str(log), "body": body})
            stub.chmod(0o755)
        spec = json.dumps({"mode": mode, "text": text, "steps": list(steps)})
        r = subprocess.run([node, str(driver), spec], capture_output=True, text=True,
                           env={**os.environ, "PATH": str(bin_dir)}, timeout=60)
        assert r.returncode == 0, r.stderr
        calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return json.loads(r.stdout), calls

    return run


def test_pi_continues_once_with_the_guards_reason(pi):
    body = 'if not payload["stop_hook_active"]:\n    ' + BLOCK
    results, calls = pi(body, steps=("end", "end", "settled", "end"))
    again = {"continue": True, "entries": [
        {"type": "custom", "customType": "earlier"},
        {"type": "custom_message", "customType": "nw-question-guard", "content": "file it",
         "display": True}]}
    assert results == [again, None, again]
    assert [c[1]["stop_hook_active"] for c in calls] == [False, True, False]
    assert calls[0] == [[], {"hook_event_name": "Stop", "session_id": "pi-session",
                             "cwd": "/work", "last_assistant_message": "Should I merge?",
                             "stop_hook_active": False}]


@pytest.mark.parametrize("mode", ["print", "json", "rpc"])
def test_pi_outside_the_terminal_asks_nothing(pi, mode):
    assert pi(mode=mode) == ([None], [])


@pytest.mark.parametrize("text", [None, "", "  \n"])
def test_pi_without_assistant_text_asks_nothing(pi, text):
    assert pi(text=text) == ([None], [])


@pytest.mark.parametrize("body", [
    None, BLOCK + "\nsys.exit(1)", "pass", 'print("not json")', 'print("null")',
    'print(json.dumps({"decision": "approve", "reason": "x"}))',
    'print(json.dumps({"decision": "block"}))'])
def test_pi_does_nothing_for_a_missing_failing_or_unreadable_command(pi, body):
    assert pi(body)[0] == [None]


def test_pi_gives_a_slow_command_up(pi):
    results, calls = pi(BLOCK + "\nsys.stdout.flush()\ntime.sleep(30)")
    assert results == [None] and len(calls) == 1


def test_pi_does_nothing_when_reading_the_session_fails(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    module = tmp_path / "ext.mjs"
    shutil.copy(AP.PI_EXTENSION_SOURCE, module)
    driver = tmp_path / "driver.mjs"
    driver.write_text(f"""
import ext from {json.dumps(module.as_uri())};
const handlers = {{}};
ext({{ on: (name, handler) => {{ handlers[name] = handler; }} }});
const ctx = {{ mode: "tui", sessionManager: {{ getBranch: () => {{ throw new Error("x"); }} }} }};
console.log(JSON.stringify((await handlers.agent_before_settle({{ entries: [] }}, ctx)) ?? null));
""")
    r = subprocess.run([node, str(driver)], capture_output=True, text=True, timeout=60)
    assert (r.returncode, r.stdout.strip()) == (0, "null"), r.stderr
