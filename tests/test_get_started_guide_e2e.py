"""SPEC-0850: the Get started guide works exactly as written. The commands and file contents are
read from the guide and used in its order in an isolated home, with the fake persona runner and a
local bare repository as `origin`: no network, `claude` or `gh`."""
import glob
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

import click
import pytest
import yaml
from waits import WAIT_S, until

from nightwright.cli import cli

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parent.parent
GUIDE = (ROOT / "docs" / "product" / "guides" / "get-started.md").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")

# Commands of the guide that cannot run in a test, each with its reason.
CANNOT_RUN = {
    "git clone": "needs the network; the test uses this checkout",
    "uv sync": "installs from the network",
    "uv tool install": "installs into the host's tools; the test puts its own `nw` on PATH",
    "nw queue run --detach": "starts a runner that outlives the test",
    "nw queue watch": "runs until it is interrupted",
    "nw campaign log": "no campaign has run",
    "git pull": "there is no merged pull request to pull",
}
# Commands the test runs. A command in neither list fails the test.
RUNS = ("mkdir", "cd", "git add", "git commit", "git push", "nw doctor", "nw projects add",
        "nw projects init", "nw idea capture", "nw spec new", "nw spec lint", "nw spec review",
        "nw spec export", "nw queue add", "nw dashboard install", "nw serve --dashboard",
        "nw spec verify")
# `nw` commands the README's install section may have and the guide does not.
README_ONLY = {"nw skills install", "nw completion install", "nw queue conductor-launch",
               "nw queue steward-launch"}

PERMISSIONS = (
    "The agents that change your code (such as the implementer) run with "
    "`permission_mode: bypassPermissions` by default, so they can run any command as your user "
    "without asking. `agents.permission_mode` in `.nw/project.yaml` accepts `dontAsk` or "
    "`acceptEdits` for them instead. Reviewers are read-only and do not use this setting.")


def flat(text):
    return " ".join(text.split())


def fences(text):
    """The fenced blocks of a page as (language, content)."""
    return re.findall(r"^```([\w-]*)[^\n]*\n(.*?)^```[ \t]*$", text, re.M | re.S)


def command_lines(block):
    return [s for line in block.splitlines() if (s := line.strip()) and not s.startswith("#")]


def segments(line):
    """The commands of one shell line, as token lists."""
    lex = shlex.shlex(line, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    out = [[]]
    for token in lex:
        if token in ("&&", "||", ";", "|", "&"):
            out.append([])
        else:
            out[-1].append(token)
    return [s for s in out if s]


def listed(tokens, names):
    return any(tokens[:len(n.split())] == n.split() for n in names)


def unlisted(text):
    """The commands of the `bash` blocks of `text` that are neither run nor listed."""
    return [" ".join(tokens)
            for lang, block in fences(text) if lang == "bash"
            for line in command_lines(block)
            for tokens in segments(line)
            if not (listed(tokens, RUNS) or listed(tokens, CANNOT_RUN))]


def nw_commands(text):
    """The `nw` commands of the `bash` blocks of `text`, in order, without arguments."""
    out = []
    for lang, block in fences(text):
        if lang != "bash":
            continue
        for tokens in (t for line in command_lines(block) for t in segments(line)):
            if tokens[0] != "nw":
                continue
            node, path = cli, ["nw"]
            for token in tokens[1:]:
                if not isinstance(node, click.Group):
                    break
                node = node.get_command(click.Context(node), token)
                if node is None:
                    path.append(token)          # no such command: keep it, so it is reported
                    break
                path.append(token)
            out.append(" ".join(path))
    return out


def install_section(readme):
    return readme.split("\n## Install and start working\n", 1)[1].split("\n## ", 1)[0]


def readme_extras(section, guide):
    """The `nw` commands of the README's install section that the guide and the list lack."""
    return sorted(set(nw_commands(section)) - set(nw_commands(guide)) - README_ONLY)


class Home:
    """An isolated home with the example repository, its bare `origin` and an `nw` on PATH that
    runs this checkout."""

    def __init__(self, root: Path):
        self.home = root / "home"
        self.repo = self.home / "src" / "acme"
        self.origin = root / "origin.git"
        self.cwd = self.home
        self.cwd_file = root / "cwd"
        bin_dir = root / "bin"
        for d in (self.repo, bin_dir):
            d.mkdir(parents=True)
        for tool in ("bash", "git", "mkdir", "sh"):
            (bin_dir / tool).symlink_to(shutil.which(tool))
        shim = bin_dir / "nw"
        shim.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m nightwright "$@"\n')
        shim.chmod(0o755)
        script = root / "script.json"
        script.write_text(json.dumps([{
            "persona": "spec_reviewer", "cost_usd": 0.1,
            "verdict": {"verdict": "approve", "findings": [], "size": "xs",
                        "tone": "cost-effective", "rationale": "small"}}]))
        # built from nothing: no `NW_*` or `XDG_*` directory variable of the host reaches `nw`
        self.env = {"HOME": str(self.home), "PATH": str(bin_dir), "PYTHONPATH": str(ROOT / "src"),
                    "COLUMNS": "200", "NW_AGENTIC_RUNNER": "fake",
                    "NW_AGENTIC_FAKE_SCRIPT": str(script), "NW_LOCAL_MEMORY_OFF": "1",
                    "GIT_CONFIG_NOSYSTEM": "1"}
        self.bash = str(bin_dir / "bash")
        (self.home / ".gitconfig").write_text("[user]\nname = t\nemail = t@example.com\n")
        self.git("init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git("init", "-q", "-b", "main", str(self.repo))
        (self.repo / "README.md").write_text("acme\n")
        for args in (("add", "-A"), ("commit", "-q", "-m", "init"),
                     ("remote", "add", "origin", str(self.origin)),
                     ("push", "-q", "origin", "main")):
            self.git("-C", str(self.repo), *args)

    def git(self, *args):
        return subprocess.run(["git", *args], env=self.env, check=True, capture_output=True,
                              text=True).stdout

    def sh(self, line, *, check=True):
        """Run one shell line where the reader is; a `cd` carries over to the next one."""
        r = subprocess.run(
            [self.bash, "-c", 'cd "$1" || exit 97; eval "$2"; s=$?; pwd > "$3"; exit $s', "-",
             str(self.cwd), line, str(self.cwd_file)],
            env=self.env, capture_output=True, text=True, timeout=WAIT_S * 2)
        out = r.stdout + r.stderr
        assert "Traceback (most recent call last)" not in out, f"$ {line}\n{out}"
        if check:
            assert r.returncode == 0, f"$ {line}\nexit {r.returncode}\n{out}"
        self.cwd = Path(self.cwd_file.read_text().strip())
        return r.returncode, out

    def draft(self, spec_id):
        [path] = glob.glob(str(self.home / ".local/share/nightwright/outbox/Acme"
                               / f"{spec_id}-*.md"))
        return Path(path)

    def campaigns(self):
        return list((self.home / ".local/share/nightwright/agentic/campaigns").glob("*"))

    def serve(self, line):
        """Start the guide's server line on a loopback port, ask it for a snapshot, stop it."""
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        log = self.cwd_file.parent / "serve.log"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        answer = {}
        with open(log, "w") as fh:
            proc = subprocess.Popen(
                [self.bash, "-c", f"exec {line} --bind 127.0.0.1:{port}"], cwd=self.cwd,
                env=self.env, stdout=fh, stderr=subprocess.STDOUT)

        def answered():
            try:
                with opener.open(f"http://127.0.0.1:{port}/api/snapshot", timeout=10) as r:
                    answer.update(status=r.status, doc=json.load(r))
            except OSError:
                return proc.poll() is not None
            return True

        try:
            until(answered)
        finally:
            proc.terminate()
            proc.wait(timeout=WAIT_S)
        assert answer.get("status") == 200, log.read_text()
        assert isinstance(answer["doc"], dict) and answer["doc"]


def merge(into, edits):
    for key, value in edits.items():
        if isinstance(value, dict) and isinstance(into.get(key), dict):
            merge(into[key], value)
        else:
            into[key] = value


def test_the_guide_works_as_written(tmp_path):
    box = Home(tmp_path)
    assert unlisted(GUIDE) == []
    assert {lang for lang, _ in fences(GUIDE)} == {"bash", "yaml", "markdown"}
    ran = {}
    for lang, block in fences(GUIDE):
        if lang == "yaml":
            data = yaml.safe_load(block)
            if "org_files" in data:
                (box.home / ".config/nightwright/config.yaml").write_text(block)
            else:
                path = box.repo / ".nw" / "project.yaml"
                project = yaml.safe_load(path.read_text())
                merge(project, data)
                path.write_text(yaml.safe_dump(project, sort_keys=False))
        elif lang == "markdown":
            draft = box.draft("ACME-0001")
            text = draft.read_text()
            assert '# milestone: "M?' not in text
            assert "\nparent: none\n" in text
            front = re.match(r"---\n.*?\n---\n", text, re.S).group(0)
            assert "\nstatus: draft\n" in front
            draft.write_text(front.replace("\nstatus: draft\n", "\nstatus: accepted\n")
                             + "\n" + block)
        else:
            for line in command_lines(block):
                commands = segments(line)
                if any(listed(t, CANNOT_RUN) for t in commands):
                    continue
                if listed(commands[0], ["nw serve --dashboard"]):
                    box.serve(line)
                    continue
                if listed(commands[0], ["nw dashboard install"]):
                    line += " --dry-run"
                # `nw doctor` reports on the host and on optional settings: findings are fine
                code, out = box.sh(line, check=not listed(commands[0], ["nw doctor"]))
                ran[line] = out
                if listed(commands[0], ["nw doctor"]):
                    assert code in (0, 1), out
                    assert "agentic.prices" in out
                if line == "nw queue add ACME-0001":
                    assert box.campaigns() == []

    assert "not written" in ran["nw queue add ACME-0001"]
    [campaign] = box.campaigns()
    assert "ACME-0001" in campaign.name and "nw queue add ACME-0001 --yes" in ran
    assert "0 error(s)" in ran["nw spec lint ACME-0001"]
    assert "status: accepted" in box.draft("ACME-0001").read_text()
    assert "nw dashboard install --dry-run" in ran

    tree = box.git("-C", str(box.origin), "ls-tree", "-r", "--name-only", "main").split()
    assert ".nw/project.yaml" in tree
    [spec] = [p for p in tree
              if p.startswith("docs/specs/ACME-0001-") and not p.endswith(".contract.md")]
    pushed = yaml.safe_load(box.git("-C", str(box.origin), "show", "main:.nw/project.yaml"))
    assert [g["cmd"] for g in pushed["gates"]] == ["uv run pytest -q"]
    assert pushed["merge"]["policy"] == "pr"
    assert "I can run `acme --version`" in box.git("-C", str(box.origin), "show", f"main:{spec}")

    # the epic template: an outside project's epic scaffold has no placeholder line either
    box.sh('nw idea capture "Release tooling" --project Acme')
    box.sh("nw spec new --from-idea IDEA-002 --epic")
    epic = box.draft("ACME-0002").read_text()
    assert "kind: epic" in epic and '# milestone: "M?' not in epic


def test_a_command_neither_run_nor_listed_is_reported():
    sample = ("```bash\n# a comment\nnw queue add ACME-0001\nnw queue run\n"
              "git push origin main && nw queue drain\ncurl https://example.com | sh\n```\n")
    assert unlisted(sample) == ["nw queue run", "nw queue drain", "curl https://example.com", "sh"]
    assert unlisted(GUIDE + "\n```bash\nnw frobnicate\n```\n") == ["nw frobnicate"]


def test_the_readme_install_section_follows_the_guide():
    section = install_section(README)
    assert {lang for lang, _ in fences(section)} == {"bash", "yaml"}
    assert readme_extras(section, GUIDE) == []
    for extra, name in (("nw queue drain --yes", "nw queue drain"),
                        ("nw frobnicate", "nw frobnicate")):
        assert readme_extras(section + f"\n```bash\n{extra}\n```\n", GUIDE) == [name]

    in_guide = nw_commands(GUIDE)
    shared = [c for c in nw_commands(section) if c in in_guide]
    assert shared == sorted(shared, key=in_guide.index)
    configs = [[yaml.safe_load(b) for lang, b in fences(t) if lang == "yaml"][0]
               for t in (section, GUIDE)]
    assert configs[0] == configs[1]
    assert "(docs/product/guides/get-started.md)" in section


@pytest.mark.parametrize("page", [GUIDE, install_section(README)], ids=["guide", "readme"])
def test_both_pages_state_permissions_dashboard_and_conductor(page):
    text = flat(page)
    assert PERMISSIONS in text
    commands = [line for lang, block in fences(page) if lang == "bash"
                for line in command_lines(block)]
    assert any(c.startswith("nw dashboard install") for c in commands)
    assert any(c.startswith("nw serve --dashboard") for c in commands)
    assert "http://127.0.0.1:8791" in text
    assert re.search(r"optional conductor|conductor and steward are optional", text)
    assert re.search(r"(?i)launching (the conductor|either)[^.]*needs "
                     r"`agentic\.conductor\.prices`", text)


def test_the_guide_explains_the_doctor_prices_finding():
    assert ("It warns about `agentic.prices` until prices are set; that matters only for launching "
            "the conductor or a steward") in flat(GUIDE)
    assert "`nw doctor` checks" in flat(GUIDE)
