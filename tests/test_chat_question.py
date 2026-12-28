"""SPEC-0828: `nw-question-guard`, the `Stop` hook that catches a question asked only in chat."""
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from test_agentic_escalations import CID, Store, _parked
from nightwright.agentic import chat_question as CQ
from nightwright.agentic import chat_question_guard as G
from nightwright.agentic import escalations as ESC
from nightwright.cli import cli
from nightwright.config import load_config

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parent / "fixtures" / "chat_endings"
SID = "5c1d9b7e-0828-4a57-9d0c-2f4b6a1e8c11"
STEWARD = "steward:Demo"


def _git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A registered project `Demo` (a git repo) with its own config and data dirs."""
    for key in ("NW_PERSONA", "NW_PERSONA_RUN", "NW_CAMPAIGN", "NW_RUN_ID", "NW_MAILBOX_ADDR",
                "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDECODE",
                "CURSOR_CONVERSATION_ID", "PI_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    for key, name in (("NW_DATA_DIR", "data"), ("NW_CONFIG_DIR", "config"),
                      ("NW_CACHE_DIR", "cache")):
        (tmp_path / name).mkdir()
        monkeypatch.setenv(key, str(tmp_path / name))
    repo = tmp_path / "demo"
    _git("init", "-q", "-b", "main", str(repo))
    _git("-C", str(repo), "commit", "-q", "--allow-empty", "-m", "start")
    ideas = Store(tmp_path / "w")
    (ideas.org / "ideas.org").write_text("#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED\n")
    ideas.idea("IDEA-7", project="Demo")
    (tmp_path / "config" / "config.yaml").write_text(yaml.safe_dump({
        "org_files": [str(ideas.org / "ideas.org")],
        "outbox_targets": {"Demo": {"repo_path": str(repo)}}}))
    monkeypatch.setattr(ESC, "_run_notify",
                        lambda argv: subprocess.CompletedProcess(argv, 0, "", ""))
    monkeypatch.setattr(G, "TIMER_S", 30)       # a loaded test box must not end the check
    return repo


def payload(repo, name="clear", **over):
    doc = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return {**doc, "cwd": str(repo), **over}


def guard(monkeypatch, capsys, doc) -> str | None:
    """The block reason for `doc`, None for no output at all."""
    text = doc if isinstance(doc, str) else json.dumps(doc)
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    capsys.readouterr()
    G.main()
    out = capsys.readouterr()
    assert out.err == ""
    if not out.out:
        return None
    said = json.loads(out.out)
    assert set(said) == {"decision", "reason"} and said["decision"] == "block"
    return said["reason"]


def nw(command: str, **fill):
    """Run one printed command through the CLI, its placeholders filled in."""
    args = shlex.split(command)
    assert args.pop(0) == "nw"
    for old, new in (("…", fill.get("text")), ("<the human's words>", fill.get("said")),
                     ("<id>", fill.get("id")), ("<campaign>", fill.get("campaign"))):
        args = [new if a == old and new else a for a in args]
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 0, r.output
    return r


def commands(reason: str) -> dict:
    found = re.findall(r"`(nw [^`]+)`", reason)
    keys = ("file", "defer", "answer", "applied")
    assert len(found) == len(keys)
    return dict(zip(keys, found))


def quoted(reason: str) -> list[str]:
    return re.findall(r'^- "(.*)"$', reason, re.M)


def file(question, frm=STEWARD, **kw):
    cfg = load_config()
    return ESC.apply_escalate(cfg, ESC.plan_escalate(cfg, None, question=question, frm=frm, **kw))


# ---- the text rules --------------------------------------------------------------------------

@pytest.mark.parametrize("sentence", [
    "Should I merge it?", "Should we wait?", "Shall I push?", "Shall we go?",
    "Do you want the old name?", "Would you like a test?", "Want me to commit this?",
    "Do you prefer tabs?", "Would you prefer a flag?", "Can I delete the folder?",
    "May I push?", "Is it OK to drop it?", "Is it okay to drop it?", "Which one do you like?",
    "Which should go first?", "Let me know which one.", "Let me know whether to push.",
    "Let me know if you want the flag.", "Tell me which to keep.", "Tell me whether it fits.",
    "It is your call.", "That is up to you.", "I need your answer.", "Please confirm.",
    "Please decide on the name.", "Please choose one.", "I am waiting for your reply.",
    "I am waiting on your reply.", "SHOULD I MERGE IT?"])
def test_a_request_is_found_wherever_it_stands(sentence):
    found = CQ.find_requests(f"{sentence} The rest is done.")
    assert [r.quote for r in found] == [sentence]


def test_a_plain_question_counts_only_as_the_last_sentence():
    assert [r.quote for r in CQ.find_requests("All green. Ready for the merge?")] == \
        ["Ready for the merge?"]
    assert CQ.find_requests("Is it ready? Yes it is, and I merged it.") == []
    assert CQ.find_requests("Ready for the merge?\n\nThe log is above.") == []
    assert CQ.find_requests("Which file failed? The store test.") == []   # no `you` / `should`
    assert CQ.find_requests("") == [] and CQ.find_requests("Done.") == []
    assert [r.quote for r in CQ.find_requests('Shall it be "merge?"')] == ['Shall it be "merge?"']


@pytest.mark.parametrize("message", [
    "Why should I care about it?", "How come the run failed?",
    "Should I retry? Because it was flaky I did.", "Should I retry? No, it passed.",
    "Ready? Yes, it is.", "Can I trust it? It turns out I can.",
    "Which would you pick? The answer is the second.",
    "Should I explain anything else?", "Any questions?", "Any other questions?",
    "Does that make sense?", "Let me know if you have questions.",
    "Let me know if there is more to do.", "Is there anything else?"])
def test_rhetorical_and_courtesy_sentences_are_not_requests(message):
    assert CQ.find_requests(message) == []


@pytest.mark.parametrize("message", [
    "```\nShould I merge?\n```", "~~~\nShould I merge?\n~~~", "````\n```\nShould I merge?\n````",
    "The prompt is `Should I merge?` now.", "> Should I merge?", "| Should I merge? |",
    "## Should I merge?", "Done.\n\n```\nunclosed: please confirm"])
def test_code_quotes_tables_and_headings_are_ignored(message):
    assert CQ.find_requests(message) == []


def test_triple_backtick_inline_code_emoji_and_underscores():
    assert [r.quote for r in CQ.find_requests("```nw``` is ready.\nShould I push?")] == \
        ["Should I push?"]
    assert [r.quote for r in CQ.find_requests("Ready for the merge? 🙂")] == \
        ["Ready for the merge?"]
    assert [r.quote for r in CQ.find_requests("**Should I edit __init__.py?**")] == \
        ["Should I edit __init__.py?"]


def test_blocks_sentences_inline_code_and_ids():
    found = CQ.find_requests("Notes:\n- Should I use e.g. the new one? (`ESC-0007`)\n"
                             "- Should I delete `a?.py`?")
    assert [r.quote for r in found] == ["Should I use e.g. the new one?",
                                        "Should I delete `a?.py`?"]
    assert [set(r.ids) for r in found] == [{"ESC-0007"}, set()]
    assert "a?.py" not in found[1].plain


def _rec(rid, question, *, sessions=(SID,), options=()):
    return {"id": rid, "question": question, "sessions": list(sessions),
            "options": [{"n": n, "label": o} for n, o in enumerate(options, 1)]}


def _left(message, records):
    return [r.quote for r in CQ.uncovered(CQ.find_requests(message), records, SID)]


def test_coverage_by_word_overlap():
    ask = "Should I restart the runner tonight?"       # content: restart, runner, tonight
    assert _left(ask, [_rec("ESC-0001", "Restart the runner?")]) == []              # 2 of 3
    assert _left(ask, [_rec("ESC-0001", "Restart it?")]) == [ask]                   # 1 of 3
    assert _left(ask, [_rec("ESC-0001", "What now?", options=["restart", "runner"])]) == []
    assert _left(ask, [_rec("ESC-0001", "Restart the runner?", sessions=["other"])]) == [ask]
    assert _left(ask, [{"id": "ESC-0001", "question": "Restart the runner?"}]) == [ask]
    half = "Should I rebase queue?"                    # content: rebase, queue
    assert _left(half, [_rec("ESC-0001", "rebase")]) == []                          # half
    assert _left("Can I?", [_rec("ESC-0001", "anything")]) == ["Can I?"]   # no content words


def test_one_record_covers_one_request_and_ids_come_first():
    a, b = "Should I restart the runner tonight?", "Should I restart the runner on Friday?"
    one = [_rec("ESC-0001", "Restart the runner?")]
    assert _left(f"{a}\n\n{b}", one) == [b]
    assert _left(f"{a}\n\n{b} See ESC-0001.", one) == [a]                  # the id takes it
    # the second record fits only the first request: both are covered all the same
    two = [_rec("ESC-0001", "Restart the runner tonight Friday?"),
           _rec("ESC-0002", "tonight restart")]
    assert _left(f"{a}\n\n{b}", two) == []
    assert _left(f"Should I ship (ESC-0002)?", [_rec("ESC-0001", "x", sessions=[])]) != []


@pytest.mark.parametrize("closer", [
    "Let me know which you prefer.", "Please confirm.", "Your call.", "That is up to you.",
    "I need your answer.", "I am waiting for your reply.", "Please choose one.",
    "Let me know whether to proceed.", "Tell me which option."])
@pytest.mark.parametrize("gap", [" ", "\n\n"])
def test_a_closer_is_part_of_the_question_it_closes(closer, gap):
    ask = "Should I restart the runner tonight?"
    assert [r.quote for r in CQ.find_requests(f"{ask}{gap}{closer}")] == [ask, closer]
    assert _left(f"{ask}{gap}{closer}", [_rec("ESC-0001", "Restart the runner?")]) == []
    assert _left(f"{ask} (ESC-0001){gap}{closer}", [_rec("ESC-0001", "x", sessions=[])]) == []
    assert _left(f"{ask}{gap}{closer}", []) == [ask]           # only the question is quoted


def test_closers_that_lead_name_an_id_or_stand_alone():
    ask = "Should I restart the runner tonight?"
    named = [_rec("ESC-0001", "x", sessions=[])]
    assert _left(f"Please confirm. {ask} (ESC-0001)", named) == []
    assert _left(f"{ask}\n\nPlease confirm ESC-0001.", named) == []       # its id goes along
    assert _left("Please confirm (ESC-0001). Your call.", named) == []
    assert _left("Your call. Please confirm.", named) == ["Your call."]   # alone: one question
    assert CQ.uncovered([], named, SID) == []


def test_a_closer_further_than_the_next_block_is_its_own_question():
    ask, offer = "Should I restart the runner tonight?", "Want me to do that?"
    filed = [_rec("ESC-0001", "Restart the runner?")]
    report = "The logs also show two stale locks."
    assert _left(f"{ask}\n\n{report}\n\n{offer}", filed) == [offer]
    assert _left(f"{ask}\n\n{offer}", filed) == []                        # the next block
    # leading, the same distance counts
    assert _left(f"Your call.\n\n{report}\n\n{ask}", filed) == ["Your call."]
    # what closes the far offer goes with it, not quoted again; its own id still covers it
    far = f"{ask}\n\n{report}\n\n{offer} Please confirm."
    assert _left(far, filed) == [offer]
    assert _left(f"{far} (ESC-0002)", [*filed, _rec("ESC-0002", "x", sessions=[])]) == []


@pytest.mark.parametrize("second", [
    "Should I tag?", "Can I go?", "Please confirm the tag.", "Please confirm `rm -r build`.",
    "Let me know whether to push."])
def test_a_short_second_question_is_no_closer(second):
    ask = "Should I restart the runner tonight?"
    assert _left(f"{ask} {second}", [_rec("ESC-0001", "Restart the runner?")]) == [second]


# ---- the guard -------------------------------------------------------------------------------

def test_the_clear_question_blocks_and_the_printed_command_files_it(env, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    reason = guard(monkeypatch, capsys, payload(env))
    assert quoted(reason) == ["Should I merge the branch now, or wait until you have looked at "
                              "it?"]
    assert "if it is no decision, say so" in reason and "`--another`" in reason
    cmds = commands(reason)
    assert all(c.startswith("nw ") and c.endswith(" --yes") for c in cmds.values())
    assert cmds["file"].startswith(f"nw queue escalate --from {STEWARD} --question")
    assert f"<campaign> --defer --from {STEWARD}" in cmds["defer"]
    nw(cmds["file"], text="Merge the branch now, or wait?")
    [rec] = ESC.list_all(load_config(), "open")
    assert (rec["question"], rec["by"], rec["sessions"]) == \
        ("Merge the branch now, or wait?", STEWARD, [SID])


def test_the_printed_defer_command_files_a_parked_campaigns_question(env, monkeypatch, capsys):
    cmds = commands(guard(monkeypatch, capsys, payload(env)))
    _parked(load_config())
    nw(cmds["defer"], text="Ship it?", campaign=CID)
    [rec] = ESC.list_all(load_config(), "open")
    assert rec["campaign"] == CID


@pytest.mark.parametrize("name", ["rhetorical", "no_question"])
def test_the_recorded_endings_without_a_request_are_silent(env, monkeypatch, capsys, name):
    assert guard(monkeypatch, capsys, payload(env, name)) is None


def test_a_courtesy_closer_is_silent(env, monkeypatch, capsys):
    doc = payload(env, last_assistant_message="Done. Is there anything else?")
    assert guard(monkeypatch, capsys, doc) is None


def test_a_record_named_by_id_covers_and_a_closed_one_does_not(env, monkeypatch, capsys):
    assert file("Unrelated wording entirely")["id"] == "ESC-0001"     # no session filed it
    assert guard(monkeypatch, capsys, payload(env, "on_dashboard")) is None
    ESC.withdraw(load_config(), "ESC-0001", "n/a", "conductor")
    assert quoted(guard(monkeypatch, capsys, payload(env, "on_dashboard"))) == \
        ["Should I ship it now, or keep the old name?"]


def test_of_two_questions_with_one_filed_only_the_other_is_quoted(env, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    # both are requests, so silence about the first one is the record's doing
    assert len(CQ.find_requests(payload(env, "two_questions")["last_assistant_message"])) == 2
    file("Keep showing finished epics on the roadmap after a week?")
    reason = guard(monkeypatch, capsys, payload(env, "two_questions"))
    assert quoted(reason) == ["Do you want the conductor to restart the runner tonight?"]


@pytest.mark.parametrize("message", [
    "Should I ship A or B? (ESC-0001) Let me know which you prefer.",
    "Should I ship the rename or keep the old name?\n\nPlease confirm."])
def test_a_filed_question_with_a_closer_is_silent(env, monkeypatch, capsys, message):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    file("Ship the rename or keep the old name?")
    assert guard(monkeypatch, capsys, payload(env, last_assistant_message=message)) is None


def test_an_overlapping_record_of_another_session_or_a_closed_one_covers_nothing(
        env, monkeypatch, capsys):
    both = payload(env, "two_questions")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "another-session")
    file("Keep showing finished epics on the roadmap after a week?")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    rec = file("Restart the runner tonight with the conductor?")
    ESC.withdraw(load_config(), rec["id"], "n/a", "conductor")
    assert len(quoted(guard(monkeypatch, capsys, both))) == 2


def test_a_session_is_told_once_per_sentence(env, monkeypatch, capsys):
    assert guard(monkeypatch, capsys, payload(env))
    assert guard(monkeypatch, capsys, payload(env)) is None
    new = payload(env, "two_questions")
    assert len(quoted(guard(monkeypatch, capsys, new))) == 2
    assert guard(monkeypatch, capsys, new) is None
    assert guard(monkeypatch, capsys, payload(env, session_id="another-session"))


def test_at_most_three_sentences_of_200_characters(env, monkeypatch, capsys):
    long = "Should I " + "keep " * 60 + "it?"
    message = "\n".join(f"- {s}" for s in
                        [long, "Should I push?", "Should I tag?", "Should I stop?", "Should I push?"])
    first = quoted(guard(monkeypatch, capsys, payload(env, last_assistant_message=message)))
    assert len(first) == 3 and len(first[0]) == 200 and first[0].endswith("…")
    assert first[1:] == ["Should I push?", "Should I tag?"]
    # the one that was not quoted was not said, so a later turn says it
    later = guard(monkeypatch, capsys, payload(env, last_assistant_message=message))
    assert quoted(later) == ["Should I stop?"]


@pytest.mark.parametrize("over", [
    {"stop_hook_active": True}, {"agent_id": "a1b2"}, {"hook_event_name": "SubagentStop"},
    {"session_id": None}, {"session_id": "../../escape"}, {"cwd": None}, {"cwd": "/"}])
def test_payloads_that_are_left_alone(env, monkeypatch, capsys, over):
    assert guard(monkeypatch, capsys, {**payload(env), **over}) is None
    assert guard(monkeypatch, capsys, payload(env))             # the same text otherwise blocks


@pytest.mark.parametrize("key,value", [
    ("NW_PERSONA", "implementer"), ("NW_PERSONA_RUN", "1"), ("NW_CAMPAIGN", CID),
    ("NW_RUN_ID", "010"), ("CLAUDE_CODE_ENTRYPOINT", "sdk-cli"),
    ("CLAUDE_CODE_ENTRYPOINT", "sdk-py"), ("NW_MAILBOX_ADDR", "conductor")])
def test_agent_runs_and_the_conductor_address_are_silent(env, monkeypatch, capsys, key, value):
    monkeypatch.setenv(key, value)
    assert guard(monkeypatch, capsys, payload(env)) is None


def test_an_interactive_entrypoint_and_a_steward_address_are_told(env, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setenv("NW_PERSONA_RUN", "0")
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Meta-Tools")
    cmds = commands(guard(monkeypatch, capsys, payload(env)))
    assert "--from steward:Meta-Tools " in cmds["file"]
    assert "--by steward:Meta-Tools " in cmds["applied"]


def test_the_registered_conductor_is_silent(env, monkeypatch, capsys):
    registry = Path(os.environ["NW_DATA_DIR"]) / "agentic" / "conductor" / "sessions.jsonl"
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps({"session_id": SID, "reader": "conductor"}) + "\n")
    assert guard(monkeypatch, capsys, payload(env)) is None


def test_only_a_registered_project_is_checked_and_a_linked_worktree_is_one(
        env, tmp_path, monkeypatch, capsys):
    stranger = tmp_path / "stranger"
    _git("init", "-q", str(stranger))
    assert guard(monkeypatch, capsys, payload(stranger)) is None
    plain = tmp_path / "plain"
    plain.mkdir()
    assert guard(monkeypatch, capsys, payload(plain)) is None
    linked = tmp_path / "elsewhere" / "wt"
    _git("-C", str(env), "worktree", "add", "-q", "-b", "side", str(linked))
    (linked / "sub").mkdir()
    reason = guard(monkeypatch, capsys, payload(linked / "sub"))
    assert f"--from {STEWARD} " in reason


# ---- the message from the transcript ---------------------------------------------------------

def _entry(kind, text, **over):
    return json.dumps({"type": kind, "isSidechain": False,
                       "message": {"content": [{"type": "text", "text": text}]}, **over})


def _from_transcript(env, tmp_path, lines):
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    doc = payload(env, transcript_path=str(path))
    del doc["last_assistant_message"]
    return doc


def test_the_message_comes_from_the_transcript_when_the_payload_has_none(
        env, tmp_path, monkeypatch, capsys):
    lines = [_entry("assistant", "Should I squash the older one?"),
             "x" * (G.TAIL_BYTES + 10),             # longer than the tail that is read
             _entry("assistant", "Should I merge the newer one?"),
             _entry("assistant", "Should I ask from a side chain?", isSidechain=True),
             json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}),
             _entry("user", "Should I answer as the user?"), "not json"]
    reason = guard(monkeypatch, capsys, _from_transcript(env, tmp_path, lines))
    assert quoted(reason) == ["Should I merge the newer one?"]


def test_a_transcript_entry_may_hold_plain_text(env, tmp_path, monkeypatch, capsys):
    line = json.dumps({"type": "assistant", "message": {"content": "Should I push it?"}})
    reason = guard(monkeypatch, capsys, _from_transcript(env, tmp_path, [line]))
    assert quoted(reason) == ["Should I push it?"]


def test_a_transcript_without_assistant_text_is_silent(env, tmp_path, monkeypatch, capsys):
    doc = _from_transcript(env, tmp_path, [_entry("user", "Should I?")])
    assert guard(monkeypatch, capsys, doc) is None


# ---- fails open ------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["", "not json", "[1]", "null", '{"hook_event_name": "Stop"}'])
def test_unreadable_input_is_silent(env, monkeypatch, capsys, text):
    assert guard(monkeypatch, capsys, text) is None


def test_a_missing_transcript_is_silent(env, monkeypatch, capsys):
    doc = payload(env)
    del doc["last_assistant_message"]
    assert guard(monkeypatch, capsys, doc) is None


def test_an_unreadable_store_is_silent(env, monkeypatch, capsys):
    store = Path(os.environ["NW_DATA_DIR"]) / "agentic" / "escalations"
    store.parent.mkdir(parents=True)
    store.write_text("not a folder")
    assert guard(monkeypatch, capsys, payload(env)) is None


def test_an_unreadable_record_is_skipped(env, monkeypatch, capsys):
    store = Path(os.environ["NW_DATA_DIR"]) / "agentic" / "escalations"
    store.mkdir(parents=True)
    (store / "ESC-0001.json").write_text("{half")
    assert guard(monkeypatch, capsys, payload(env))


def test_a_state_that_cannot_be_read_says_nothing(env, monkeypatch, capsys):
    state = Path(os.environ["NW_DATA_DIR"]) / "agentic" / "chat_questions"
    state.parent.mkdir(parents=True)
    state.write_text("not a folder")
    assert guard(monkeypatch, capsys, payload(env)) is None


def test_a_hanging_lookup_is_ended_by_the_timer(env, monkeypatch, capsys):
    def hang(cwd):
        try:
            time.sleep(30)
        except Exception:               # the timer must pass a handler like this
            pass

    monkeypatch.setattr(G, "_project", hang)
    monkeypatch.setattr(G, "TIMER_S", 0.2)
    start = time.monotonic()
    assert guard(monkeypatch, capsys, payload(env)) is None
    assert time.monotonic() - start < 10


def test_the_timer_is_under_a_second():
    assert G.TIMER_S == 0.8


def test_a_message_with_no_request_is_judged_without_the_heavy_imports(env):
    code = ("import sys\nfrom nightwright.agentic import chat_question_guard as G\n"
            "G.TIMER_S = 30\n"
            "assert G.check(sys.stdin.read(), {}) is None\n"
            "print([m for m in ('click', 'yaml', 'rich', 'nightwright.config') "
            "if m in sys.modules])\n")
    r = subprocess.run([sys.executable, "-c", code],
                       input=json.dumps(payload(env, "no_question")),
                       capture_output=True, text=True, check=True)
    assert r.stdout.strip() == "[]"


def test_the_console_script_is_declared():
    text = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert 'nw-question-guard = "nightwright.agentic.chat_question_guard:main"' in text


# ---- the record's sessions, closing from chat, a second question -----------------------------

def test_filed_and_joined_records_hold_the_session(env, monkeypatch):
    assert "sessions" not in file("Asked from a shell?")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "one")
    assert file("Asked in a chat?")["sessions"] == ["one"]
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "two")
    joined = file("Asked in a chat?")                          # the same asker joins again
    assert joined["existing"] and joined["sessions"] == ["one", "two"]
    assert file("Asked in a chat?")["sessions"] == ["one", "two"]
    assert file("Asked from a shell?")["sessions"] == ["two"]
    assert ESC.read(load_config(), joined["id"])["sessions"] == ["one", "two"]


def test_a_campaigns_record_holds_the_session_when_filed_and_joined(env, monkeypatch):
    cfg = load_config()
    _parked(cfg)
    ask = ["queue", "escalate", CID, "--question", "ship it?", "--from", STEWARD, "--yes"]
    for sid in ("one", "two"):
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
        assert CliRunner().invoke(cli, ask).exit_code == 0
    [rec] = ESC.list_all(cfg, "open")
    assert rec["sessions"] == ["one", "two"]


def test_closing_from_chat_leaves_nothing_for_the_steward(env, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    cmds = commands(guard(monkeypatch, capsys, payload(env)))
    nw(cmds["file"], text="Merge the branch now?")
    nw(cmds["answer"], id="ESC-0001", text="merge it", said="yes, merge it")
    cfg = load_config()
    assert ESC.unapplied(cfg, ESC.read(cfg, "ESC-0001"))
    nw(cmds["applied"], id="ESC-0001", text="merged")
    rec = ESC.read(cfg, "ESC-0001")
    assert rec["status"] == "answered" and rec["apply"]["applied_by"] == STEWARD
    assert not ESC.unapplied(cfg, rec)
    assert ESC.apply_due(cfg) == []


def test_the_printed_command_with_idea_and_another_files_a_second_question(
        env, monkeypatch, capsys):
    file("Keep the old name?", idea="IDEA-7")
    cmds = commands(guard(monkeypatch, capsys, payload(env)))
    second = cmds["file"].replace(" --yes", " --idea IDEA-7 --yes")
    args = shlex.split(second.replace("…", "Merge now?"))[1:]
    refused = CliRunner().invoke(cli, args)
    assert refused.exit_code != 0 and "--another" in refused.output
    nw(second.replace(" --yes", " --another --yes"), text="Merge now?")
    assert sorted(r["question"] for r in ESC.list_all(load_config(), "open")) == \
        ["Keep the old name?", "Merge now?"]


def test_the_orient_skill_says_the_rule_is_checked():
    text = (Path(__file__).parents[1] / "skills" / "nw-orient" / "SKILL.md").read_text("utf-8")
    flat = " ".join(text.split())
    assert "A hook checks this at the end of a turn (SPEC-0828)" in flat
    assert "a session outside a steward files with `--from steward:<P>`" in flat
