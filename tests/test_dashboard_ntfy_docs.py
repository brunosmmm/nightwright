"""SPEC-0848: the phone notification guide: its commands and options exist, it has every section,
it is linked, and it says what to do for every problem `status` can report."""
import re
import shlex
from pathlib import Path

import pytest

from nightwright.agentic import cli_dashboard as CLI
from nightwright.agentic.dashboard import ntfy as N
from nightwright.agentic.dashboard import ntfy_buttons as NB

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs/product/guides/phone-notifications.md"
TEXT = GUIDE.read_text(encoding="utf-8")
FLAT = " ".join(TEXT.split())
SCRIPT = (ROOT / "src/nightwright/agentic/dashboard/ntfy_server_setup.sh").read_text()
SCRIPT_OPTIONS = set(re.findall(r"^\s+(--[a-z-]+)\) ", SCRIPT, re.M))
# options of other programs the guide names
OTHER_OPTIONS = {"--user"}


def nw_commands():
    """Every `nw dashboard …` the guide shows, as words."""
    return [shlex.split(m, comments=True) for m in
            re.findall(r"nw dashboard[^`\n|>)]*", TEXT)]


def resolve(words):
    """The click command for `dashboard …` and the words after it."""
    cmd, rest = CLI.dashboard_group, words[2:]
    while rest and hasattr(cmd, "commands"):
        name = rest[0].rstrip(".,:;")
        assert name in cmd.commands, words
        cmd, rest = cmd.commands[name], rest[1:]
    return cmd, rest


def test_every_command_and_option_it_names_exists():
    named = set()
    for words in nw_commands():
        cmd, rest = resolve(words)
        named.add(cmd.name)
        opts = {o for p in cmd.params for o in p.opts}
        for w in rest:
            if w.startswith("--"):
                assert w in opts, words
    assert {"server-script", "enroll", "phone", "test", "remove", "status", "install"} <= named
    assert SCRIPT_OPTIONS == {"--new-key", "--new-phone-password"}
    every = set(SCRIPT_OPTIONS) | OTHER_OPTIONS
    todo = [CLI.dashboard_group]
    while todo:
        cmd = todo.pop()
        every |= {o for p in cmd.params for o in p.opts}
        todo += list(getattr(cmd, "commands", {}).values())
    assert set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", TEXT)) <= every
    for option in SCRIPT_OPTIONS:
        assert f"sudo bash nw-ntfy-server.sh {option}" in TEXT


@pytest.mark.parametrize("section", [
    "What you get and what it needs", "Step 1: the server", "Step 2: nw's computer",
    "Step 3: the phone", "The story of your time away", "A second phone", "A lost or replaced phone",
    "Answering with a button", "A new key, or a new nw computer", "Updating ntfy", "Removing everything",
    "What is stored where, and who could read it", "When something is wrong"])
def test_it_has_every_section(section):
    body = TEXT.split(f"\n## {section}\n")
    assert len(body) == 2 and len(body[1].split("\n## ")[0].strip()) > 100


def test_it_says_what_the_spec_asks_of_those_sections():
    for said in ("remove the lost device", "--new-phone-password", "12 hours",
                 "does not work on another computer", "With the key", "With the phone's password",
                 "Tailscale admin console", "```text", "priority 4", "priority 5"):
        assert said in FLAT, said


def test_it_says_when_the_away_story_comes_and_what_it_costs():
    for said in ("8 hours", "three items", "while you were away", "once per time away",
                 "`ntfy` channel", "the opening sentence", "`agentic.story.daily_usd`",
                 "`agentic.story.phone_after_hours`; `0` turns",
                 "answering a question from the phone: that counts as a visit"):
        assert said in FLAT, said


def test_every_problem_status_reports_is_in_it():
    wrong = TEXT.split("\n## When something is wrong\n")[1]
    assert set(N.PROBLEMS) == {"unreachable", "key_refused", "key_locked", "open"}
    for what, _ in N.PROBLEMS.values():
        row, = [line for line in wrong.splitlines() if line.startswith(f"| {what} |")]
        assert len(row.split("|")[2].strip()) > 20


def test_it_names_no_computer_of_the_author():
    assert "morais" not in TEXT.lower() and "morais" not in SCRIPT.lower()
    for path in (ROOT / "src/nightwright/agentic").rglob("*ntfy*"):
        if path.is_file() and path.suffix in (".py", ".sh"):
            assert "morais" not in path.read_text().lower(), path


@pytest.mark.parametrize("path,link", [
    ("docs/product/guides/index.md", "(phone-notifications.md)"),
    ("mkdocs.yml", "guides/phone-notifications.md"),
    ("docs/WORKFLOW.md", "(./product/guides/phone-notifications.md)")])
def test_it_is_linked(path, link):
    assert link in (ROOT / path).read_text(encoding="utf-8")


def test_the_commands_point_to_it():
    assert CLI.NTFY_GUIDE == GUIDE.relative_to(ROOT).as_posix()
    for name in ("group", "enroll"):
        cmd = CLI.ntfy_group if name == "group" else CLI.ntfy_group.commands[name]
        assert CLI.NTFY_GUIDE in cmd.help


def test_the_buttons_section_says_which_what_and_the_lost_phone_steps():
    section = " ".join(TEXT.split("\n## Answering with a button\n")[1].split("\n## ")[0].split())
    for topic in NB.BUTTON_TOPICS:
        assert f"`{topic}`" in section, topic
    for said in ("`security`", "Recorded: ESC-0012", "Not recorded: ESC-0012",
                 "lock screen", "remove the device in Tailscale first", "--new-phone-password",
                 "nw dashboard ntfy remove", "another login, or a tagged node",
                 "Another device logged in as you", "24 hours"):
        assert said in section, said


def test_the_conductor_skill_says_to_give_a_topic_and_when_security():
    skill = " ".join((ROOT / "skills/nw-conduct/SKILL.md").read_text(encoding="utf-8").split())
    assert "Give `--topic` on every question" in skill
    assert "`security` for anything about security" in skill
    assert "`human_settings`, `security` (and every `kind: cost` record)" in skill
