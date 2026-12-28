"""SPEC-0859: background git never asks for a key. A fake `ssh` on PATH records its arguments
and environment, answers `-G`, and refuses or serves the repository from this computer; no real
network and no real agent."""
import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from test_agentic_close import _commit, _git, _git_env  # noqa: F401
from nightwright.agentic import federation_actions as FA
from nightwright.agentic import git_net as GN
from nightwright.agentic import gitops as git
from nightwright.agentic import postcheck as PC
from nightwright.agentic import queue as Q
from nightwright.agentic import remainders as RMD
from nightwright.agentic import store
from nightwright.cli import cli
from nightwright.tui import agentic_model as AM

pytestmark = pytest.mark.fast

FAKE = r'''#!{python}
import json, os, subprocess, sys
from pathlib import Path
home = Path({home!r})
args = sys.argv[1:]
with open(home / "calls.jsonl", "a") as f:
    f.write(json.dumps({{"args": args, "env": dict(os.environ)}}) + "\n")
mode = (home / "mode").read_text()
if "-G" in args:
    print("hostname github.com")
    if mode in ("proxyjump", "proxycommand"):
        print(mode + " bastion")
    sys.exit(0)
if mode in ("ok", "proxyjump", "proxycommand"):
    sys.exit(subprocess.call(["sh", "-c", args[-1]]))
sys.stderr.write((home / "error").read_text() + "\n")
sys.exit(255)
'''
REFUSED = "git@github.com: Permission denied (publickey)."
AGENT = "sign_and_send_pubkey: signing failed: agent refused operation\n" + REFUSED
NO_WRITE = "ERROR: Permission to o/r.git denied to someone."
NETWORK = "ssh: connect to host github.com port 22: Network is unreachable"


class Fake:
    def __init__(self, home: Path):
        self.home = home
        self.set("refuse")

    def set(self, mode, error=REFUSED):
        (self.home / "mode").write_text(mode)
        (self.home / "error").write_text(error)

    def calls(self) -> list[dict]:
        path = self.home / "calls.jsonl"
        return [json.loads(ln) for ln in path.read_text().splitlines()] if path.is_file() else []

    def contacts(self) -> list[dict]:
        return [c for c in self.calls() if "-G" not in c["args"]]


def install_fake_ssh(tmp_path, monkeypatch) -> Fake:
    home = tmp_path / "fake-ssh"
    home.mkdir()
    exe = home / "ssh"
    exe.write_text(FAKE.format(python=sys.executable, home=str(home)))
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{home}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(home))
    for name in ("GIT_SSH", "GIT_SSH_COMMAND", "GIT_ASKPASS", "SSH_ASKPASS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/agent.sock")
    return Fake(home)


@pytest.fixture
def w(tmp_path, _git_env, monkeypatch):
    """A clone whose `origin` is an SSH URL the fake serves from a bare repository."""
    bare = tmp_path / "origin.git"
    bare.mkdir()
    _git(bare, "init", "-q", "--bare", "-b", "main")
    root = tmp_path / "root"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _commit(root, "a.txt", "a\n", "init")
    _git(root, "push", "-q", str(bare), "main")
    _git(root, "remote", "add", "origin", f"git@github.com:{bare}")
    fake = install_fake_ssh(tmp_path, monkeypatch)
    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
           "agentic": {}}
    return SimpleNamespace(cfg=cfg, root=root, bare=bare, fake=fake, tmp=tmp_path)


def _keys(w, on=True):
    w.cfg["agentic"] = {"background_git": {"use_key_store": on}}


def _refusals(w):
    return [r for r in Q.read_journal(w.cfg) if r["kind"] == "git_signin_failed"]


def _fetch(w, **kw):
    GN.fetch(w.cfg, w.root, "origin", "main", **kw)


def _push(w):
    GN.push_branch(w.cfg, w.root, "origin", "main", set_upstream=False)


CALLS = {
    "fetch": _fetch,
    "push_branch": _push,
    "remote_tip": lambda w: GN.remote_tip(w.cfg, w.root, "origin", "main"),
    "push_leased": lambda w: GN.push_leased(w.cfg, w.root, "origin", "topic", None),
}


def _spy(monkeypatch):
    seen, real = [], git.git

    def spy(repo, *args, **kw):
        if {"fetch", "push", "ls-remote"} & set(args):
            seen.append((args, kw.get("env")))
        return real(repo, *args, **kw)

    monkeypatch.setattr(git, "git", spy)
    return seen


@pytest.mark.parametrize("call", CALLS)
def test_a_background_call_cannot_prompt(w, monkeypatch, call):
    _git(w.root, "config", "core.sshCommand", "ssh -o BatchMode=no -i /dev/null")
    w.fake.set("ok")
    seen = _spy(monkeypatch)
    CALLS[call](w)
    assert seen
    for args, env in seen:
        assert args[:2] == ("-c", "credential.helper=")
        assert env["SSH_AUTH_SOCK"] == ""
    for c in w.fake.contacts():
        env, args = c["env"], c["args"]
        assert (env["GIT_TERMINAL_PROMPT"], env["GIT_ASKPASS"], env["SSH_ASKPASS"],
                env["SSH_ASKPASS_REQUIRE"], env["GCM_INTERACTIVE"], env["GIT_SSH_VARIANT"],
                env["SSH_AUTH_SOCK"]) == ("0", "", "", "never", "never", "ssh", "")
        text = " ".join(args)
        for option in ("BatchMode=yes", "IdentityAgent=none", "ControlMaster=no",
                       "PubkeyAcceptedAlgorithms=-sk-*,webauthn-*"):
            assert f"-o {option}" in text
        assert args[:2] == ["-o", "BatchMode=yes"]              # before the user's own options
        assert text.index("BatchMode=yes") < text.index("BatchMode=no") < text.index("-i ")


@pytest.mark.parametrize("call", CALLS)
def test_use_key_store_keeps_the_agent_and_helpers_but_no_prompts(w, monkeypatch, call):
    _keys(w)
    w.fake.set("ok")
    seen = _spy(monkeypatch)
    CALLS[call](w)
    assert seen and all("-c" not in args and "SSH_AUTH_SOCK" not in env for args, env in seen)
    for c in w.fake.contacts():
        assert c["env"]["SSH_AUTH_SOCK"] == "/run/agent.sock"
        assert c["env"]["GIT_TERMINAL_PROMPT"] == "0" and c["env"]["SSH_ASKPASS_REQUIRE"] == "never"
        assert "BatchMode=yes" in c["args"] and "IdentityAgent=none" not in c["args"]


def test_only_a_real_true_turns_the_key_store_on():
    for value in ("true", 1, "yes", None):
        assert not GN.use_key_store({"agentic": {"background_git": {"use_key_store": value}}})
    assert not GN.use_key_store({}) and not GN.use_key_store({"agentic": {"background_git": 1}})
    assert GN.use_key_store({"agentic": {"background_git": {"use_key_store": True}}})


@pytest.mark.parametrize("url,host,dest,port", [
    ("git@github.com:o/r.git", "github.com", "git@github.com", None),
    ("work:o/r.git", "work", "work", None),
    ("ssh://me@git.example:2222/o/r", "git.example", "me@git.example", 2222),
    ("https://git.example/o/r", "git.example", None, None),
    ("file:///srv/r.git", None, None, None),
    ("/srv/r.git", None, None, None),
    ("../r.git", None, None, None)])
def test_the_host_and_ssh_destination_of_a_remote(url, host, dest, port):
    assert GN._parse(url) == (host, dest, port)


def test_another_host_is_named_by_its_host_name():
    assert GN.host_name("github.com") == "GitHub"
    assert GN.host_name("git.example") == "git.example" and GN.host_name(None) == "the remote"


def test_a_git_ssh_program_keeps_its_path(w, monkeypatch):
    monkeypatch.setenv("GIT_SSH", str(w.fake.home / "ssh"))
    w.fake.set("ok")
    _fetch(w)
    assert "BatchMode=yes" in w.fake.contacts()[0]["args"]


@pytest.mark.parametrize("env,config,used", [
    ("ssh -i /env", "ssh -i /config", "/env"),
    (None, "ssh -i /config", "/config"),
    (None, None, "/program")])
def test_the_ssh_command_is_the_one_git_would_have_used(w, monkeypatch, env, config, used):
    program = w.tmp / "wrap" / "ssh"                     # `GIT_SSH` is a program, not a command
    program.parent.mkdir()
    program.write_text(f'#!/bin/sh\nexec "{w.fake.home / "ssh"}" -i /program "$@"\n')
    program.chmod(0o755)
    monkeypatch.setenv("GIT_SSH", str(program))
    if env:
        monkeypatch.setenv("GIT_SSH_COMMAND", env)
    if config:
        _git(w.root, "config", "core.sshCommand", config)
    w.fake.set("ok")
    _fetch(w)
    [call] = w.fake.contacts()
    assert [a for a in call["args"] if a in ("/env", "/config", "/program")] == [used]
    assert "BatchMode=yes" in call["args"]


def test_variables_before_the_ssh_program_stay_before_it(w, monkeypatch):
    monkeypatch.setenv("GIT_SSH_COMMAND", "FOO='a b' ssh -o BatchMode=no")
    w.fake.set("ok")
    _fetch(w)
    [call] = w.fake.contacts()
    assert call["env"]["FOO"] == "a b"
    assert call["args"][:2] == ["-o", "BatchMode=yes"] and "BatchMode=no" in call["args"]


@pytest.mark.parametrize("how", ["proxyjump", "proxycommand", "program"])
def test_an_ssh_remote_is_not_tried_when_silence_cannot_be_ensured(w, monkeypatch, how):
    if how == "program":
        plink = w.fake.home / "plink"
        plink.write_text((w.fake.home / "ssh").read_text())
        plink.chmod(0o755)
        monkeypatch.setenv("GIT_SSH_COMMAND", "plink")
        w.fake.set("ok")
    else:
        w.fake.set(how)
    with pytest.raises(GN.SignInBlocked, match="not tried"):
        _fetch(w)
    assert w.fake.contacts() == []
    [line] = _refusals(w)
    assert ("is not `ssh`" if how == "program" else "ProxyJump or ProxyCommand") in line["detail"]
    _keys(w)                                    # the human says the agent does not ask
    _fetch(w)
    assert w.fake.contacts()


@pytest.mark.parametrize("message", [
    REFUSED, "agent refused operation", "sign_and_send_pubkey: failed",
    "Host key verification failed.", "fatal: Authentication failed for 'x'",
    "fatal: could not read Username", "fatal: could not read Password",
    "fatal: terminal prompts disabled", "The requested URL returned error: 401",
    "The requested URL returned error: 403", "ERROR: Repository not found.", NO_WRITE])
def test_a_refusal_is_remembered_and_no_process_starts_again(w, monkeypatch, message):
    w.fake.set("refuse", message)
    with pytest.raises(GN.SignInBlocked, match="could not sign in to GitHub in the background"):
        _fetch(w)
    rec = GN.record(w.cfg, w.root, "origin")
    assert (rec["root"], rec["remote"], rec["host"]) == (str(w.root), "origin", "github.com")
    assert rec["at"] and rec["config"] and message.splitlines()[0][:30] in rec["detail"]
    before, seen = len(w.fake.calls()), _spy(monkeypatch)
    for call in CALLS.values():
        with pytest.raises(GN.SignInBlocked, match="use_key_store: true"):
            call(w)
    assert len(w.fake.calls()) == before and seen == []
    assert len(_refusals(w)) == 1


def test_a_network_failure_is_not_a_refusal(w):
    w.fake.set("refuse", NETWORK)
    for _ in range(2):
        with pytest.raises(git.GitError) as e:
            _fetch(w)
        assert not isinstance(e.value, GN.SignInBlocked)
    assert len(w.fake.contacts()) == 2 and GN.record(w.cfg, w.root, "origin") is None


@pytest.mark.parametrize("keys,local,refused", [(True, False, True), (False, False, False),
                                                (True, True, False)])
def test_a_timeout_counts_only_with_the_key_store_and_a_remote_host(w, monkeypatch, keys, local,
                                                                    refused):
    _keys(w, keys)
    if local:
        _git(w.root, "remote", "set-url", "origin", str(w.bare))
    real = git.git

    def slow(repo, *args, **kw):
        if "fetch" in args:
            raise git.GitError(["git", "fetch"], -1, "timed out after 60s")
        return real(repo, *args, **kw)

    monkeypatch.setattr(git, "git", slow)
    with pytest.raises(git.GitError) as e:
        _fetch(w)
    assert isinstance(e.value, GN.SignInBlocked) is refused
    assert (GN.record(w.cfg, w.root, "origin") is not None) is refused


@pytest.mark.parametrize("url", ["path", "file"])
def test_a_local_remote_keeps_working(w, url):
    _git(w.root, "remote", "set-url", "origin",
         str(w.bare) if url == "path" else f"file://{w.bare}")
    _fetch(w)
    _push(w)
    assert w.fake.calls() == []


def test_a_sign_in_refused_during_a_push_blocks_fetching(w):
    w.fake.set("refuse", AGENT)
    with pytest.raises(GN.SignInBlocked):
        _push(w)
    assert GN.record(w.cfg, w.root, "origin", "write") is None
    assert GN.record(w.cfg, w.root, "origin", "read")
    w.fake.set("ok")
    before = len(w.fake.calls())
    with pytest.raises(GN.SignInBlocked):
        _fetch(w)
    assert len(w.fake.calls()) == before


@pytest.mark.parametrize("message", [NO_WRITE, "The requested URL returned error: 403"])
def test_a_push_without_permission_does_not_block_fetching(w, message):
    w.fake.set("refuse", message)
    with pytest.raises(GN.SignInBlocked):
        _push(w)
    assert GN.record(w.cfg, w.root, "origin") is None
    assert GN.record(w.cfg, w.root, "origin", "write")
    w.fake.set("ok")
    _fetch(w)
    before = len(w.fake.calls())
    for call in ("push_branch", "push_leased"):
        with pytest.raises(GN.SignInBlocked):
            CALLS[call](w)
    assert len(w.fake.calls()) == before


def test_a_worktree_shares_the_record_of_its_repository(w):
    tree = w.tmp / "tree"
    _git(w.root, "worktree", "add", "-q", "-b", "side", str(tree))
    with pytest.raises(GN.SignInBlocked):
        GN.push_branch(w.cfg, tree, "origin", "side")
    before = len(w.fake.calls())
    with pytest.raises(GN.SignInBlocked):
        _fetch(w)
    assert len(w.fake.calls()) == before


def _blocked(w):
    w.fake.set("refuse")
    with pytest.raises(GN.SignInBlocked):
        _fetch(w)
    w.fake.set("ok")
    with pytest.raises(GN.SignInBlocked):
        _fetch(w)


@pytest.mark.parametrize("change", ["url", "pushurl", "sshCommand", "credential", "insteadOf",
                                    "project", "sshconfig", "setting"])
def test_a_configuration_change_allows_a_new_attempt(w, change):
    _blocked(w)
    if change == "url":
        _git(w.root, "remote", "set-url", "origin", f"git@github.com:{w.bare}/")
    elif change == "pushurl":
        _git(w.root, "config", "remote.origin.pushurl", f"git@github.com:{w.bare}")
    elif change == "sshCommand":
        _git(w.root, "config", "core.sshCommand", "ssh -v")
    elif change == "credential":
        _git(w.root, "config", "credential.useHttpPath", "true")
    elif change == "insteadOf":
        _git(w.root, "config", "url.git@other:.insteadOf", "other:")
    elif change == "project":
        (w.root / ".nw").mkdir()
        (w.root / ".nw" / "project.yaml").write_text("base: main\n")
    elif change == "sshconfig":
        (w.fake.home / ".ssh").mkdir()
        (w.fake.home / ".ssh" / "config").write_text("Host x\n")
    else:
        w.cfg["agentic"] = {"background_git": {"use_key_store": True}}
    _fetch(w)
    assert GN.record(w.cfg, w.root, "origin") is None


def test_another_remote_changing_does_not_lift_the_refusal(w):
    _blocked(w)
    _git(w.root, "remote", "add", "other", str(w.bare))
    with pytest.raises(GN.SignInBlocked):
        _fetch(w)


def test_a_foreground_call_signs_in_as_before_and_lifts_the_refusal(w):
    w.fake.set("refuse", NO_WRITE)
    with pytest.raises(GN.SignInBlocked):
        _push(w)
    _blocked(w)
    before = len(w.fake.contacts())
    _fetch(w, foreground=True)
    [call] = w.fake.contacts()[before:]
    assert call["env"]["SSH_AUTH_SOCK"] == "/run/agent.sock"
    assert "BatchMode=yes" not in call["args"] and "GIT_ASKPASS" not in call["env"]
    assert list(GN.records_dir(w.cfg).glob("*.json")) == []


def test_a_failed_foreground_call_records_and_removes_nothing(w):
    with pytest.raises(git.GitError) as e:
        _fetch(w, foreground=True)
    assert not isinstance(e.value, GN.SignInBlocked)
    assert list(GN.records_dir(w.cfg).glob("*.json")) == []
    _blocked(w)
    w.fake.set("refuse")
    with pytest.raises(git.GitError):
        _fetch(w, foreground=True)
    assert GN.record(w.cfg, w.root, "origin")


def test_when_ssh_cannot_be_asked_nothing_is_contacted_or_recorded(w):
    exe = w.fake.home / "ssh"
    exe.write_text(exe.read_text().replace('if "-G" in args:\n',
                                           'if "-G" in args:\n    sys.exit(3)\n'))
    with pytest.raises(git.GitError) as e:
        _fetch(w)
    assert not isinstance(e.value, GN.SignInBlocked)
    assert w.fake.contacts() == [] and GN.record(w.cfg, w.root, "origin") is None


def test_one_journal_line_per_record_and_an_unreadable_one_is_replaced(w):
    for _ in range(2):              # as two calls refused at the same time would
        GN._refuse(w.cfg, "fetch", str(w.root), "origin", "github.com", "no")
    assert len(_refusals(w)) == 1 and list(GN.records_dir(w.cfg).glob("*.tmp")) == []
    [path] = GN.records_dir(w.cfg).glob("*.json")
    path.write_text("not json")
    assert GN.record(w.cfg, w.root, "origin") is None
    GN._refuse(w.cfg, "fetch", str(w.root), "origin", "github.com", "again")
    assert GN.record(w.cfg, w.root, "origin")["detail"] == "again" and len(_refusals(w)) == 2


def test_a_resume_of_an_unknown_campaign_does_not_fail(w):
    _blocked(w)
    GN.human_resumed(w.cfg, "SPEC-0001-20261228-none")
    assert GN.record(w.cfg, w.root, "origin")


# ---- blocked split remainders and post-merge checks journal nothing more ---------------------

def _refused(*a, **k):
    raise GN.SignInBlocked(["git", "fetch"], 1, "could not sign in")


def test_a_blocked_split_remainder_waits_and_says_nothing(w, monkeypatch):
    monkeypatch.setattr(GN, "fetch", _refused)
    monkeypatch.setattr(RMD, "eligible", lambda state: True)
    monkeypatch.setattr(RMD.P, "project_config", lambda *a: {})
    monkeypatch.setattr(RMD, "_project", lambda state: "demo")
    monkeypatch.setattr(RMD.CL, "_close_cfg", lambda *a: {"remote": "origin", "base": "main"})
    state = {"id": CID, "close": {"merged_sha": "0" * 40}, "repo": {"root": str(w.root)},
             "spec": {"rel_path": "a.md"}}
    events = []
    RMD.on_merged(w.cfg, state, events)
    assert events == [] and RMD.load(w.cfg, CID)["merge_pending"]
    assert not RMD.load(w.cfg, CID).get("read_error")


def test_a_blocked_results_publish_keeps_the_reason_and_journals_nothing(w, monkeypatch):
    monkeypatch.setattr(GN, "fetch", _refused)
    PC.publish(w.cfg, str(w.root), "main", {"remote": "origin"})
    assert "could not sign in" in PC._entry(w.cfg, PC._slot(str(w.root), "main"))["error"]
    assert Q.read_journal(w.cfg) == []


def test_a_blocked_fetch_of_the_checks_tick_journals_nothing(w, monkeypatch):
    fetched = []

    def refused(*a, **k):
        fetched.append(a)
        _refused()

    monkeypatch.setattr(GN, "fetch", refused)
    monkeypatch.setattr(PC, "_interval", lambda cfg: 60)
    monkeypatch.setattr(PC, "_sweep", lambda cfg: None)
    monkeypatch.setattr(PC, "_pr_repos", lambda cfg: {
        (str(w.root), "main"): {"mcfg": {}, "propose": False, "waiting": True}})
    PC.follow_remotes(w.cfg)
    assert fetched and Q.read_journal(w.cfg) == []


# ---- who lifts a refusal by resuming -------------------------------------------------------

CID = "SPEC-0001-20261228-abcd"


@pytest.fixture
def parked(w, monkeypatch):
    _blocked(w)
    state = w.tmp / "data" / "agentic" / "campaigns" / CID
    state.mkdir(parents=True)
    monkeypatch.setattr(store, "read_state",
                        lambda cfg, cid: {"id": cid, "repo": {"root": str(w.root)}})
    applied = []
    monkeypatch.setattr(Q, "plan_resume", lambda cfg, cid, **kw: {
        "campaign": cid, "to": "IMPLEMENTING", "by": kw.get("by")})
    monkeypatch.setattr(Q, "apply_resume", lambda cfg, plan, **kw: applied.append(plan) or {})
    w.applied = applied
    return w


@pytest.mark.parametrize("args,env,lifted", [
    (["--yes"], None, True),
    (["--yes", "--by", "human"], "conductor", True),
    (["--yes", "--by", "conductor"], None, False),
    (["--yes"], "conductor", False),
    (["--yes", "--by", "steward:Meta-Tools"], None, False),
    ([], None, False),
])
def test_only_the_humans_resume_on_the_command_line_lifts_it(parked, monkeypatch, args, env,
                                                             lifted):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    if env:
        monkeypatch.setenv("NW_MAILBOX_ADDR", env)
    monkeypatch.setattr("nightwright.agentic.cli_queue._print_plan", lambda *a: None,
                        raising=False)
    cfg = {**parked.cfg, "outbox_targets": {"Meta-Tools": {"repo_path": str(parked.root)}}}
    monkeypatch.setattr("nightwright.cli.load_config", lambda *a, **k: cfg)
    r = CliRunner().invoke(cli, ["queue", "resume", CID, "--json", *args], obj=cfg)
    assert r.exit_code == 0, r.output
    assert (GN.record(parked.cfg, parked.root, "origin") is None) is lifted


def test_the_terminal_apps_resume_lifts_it(parked):
    AM.queue_action(parked.cfg, "resume", CID)
    assert parked.applied and GN.record(parked.cfg, parked.root, "origin") is None


def test_a_federation_action_leaves_it(parked, monkeypatch):
    monkeypatch.setattr(FA, "_journal", lambda *a: None)
    monkeypatch.setattr(FA, "_finish", lambda *a: None)
    FA._resume(parked.cfg, "u1", {"action": {"campaign": CID}})
    assert parked.applied[0]["by"] == "human"
    assert GN.record(parked.cfg, parked.root, "origin")


def test_only_the_three_human_callers_lift_a_refusal_by_resuming():
    """The queue's own resumes and an applied automatic answer go through `apply_resume`,
    which must not do it."""
    src = Path(GN.__file__).parents[1]
    callers = {p.name for p in src.rglob("*.py")
               if p.name != "git_net.py" and ("human_resumed(" in p.read_text()
                                              or "git_net.forget(" in p.read_text())}
    assert callers == {"cli_queue.py", "parked.py", "agentic_model.py"}


# ---- evidence of the human's fetch ---------------------------------------------------------

def _advance(w):
    other = w.tmp / "other"
    _git(w.tmp, "clone", "-q", str(w.bare), str(other))
    _commit(other, "b.txt", "b\n", "more")
    _git(other, "push", "-q", "origin", "main")


@pytest.mark.parametrize("moved", [True, False])
def test_the_humans_fetch_is_evidence(w, moved):
    w.fake.set("ok")
    _fetch(w)
    if moved:
        _advance(w)
    since = (w.root / ".git" / "FETCH_HEAD").stat().st_mtime + 0.05
    assert GN.evidence(w.root, "origin", "main", since) is None
    os.utime(w.root / ".git" / "FETCH_HEAD", (0, 0))
    subprocess.run(["sleep", "0.1"], check=True)    # past `since` on a coarse file clock
    _git(w.root, "fetch", "-q", "origin")
    assert GN.evidence(w.root, "origin", "main", since) >= since


def test_an_old_reflog_rewritten_or_another_branch_is_no_evidence(w):
    w.fake.set("ok")
    _fetch(w)
    log = w.root / ".git" / "logs" / "refs" / "remotes" / "origin" / "main"
    later = log.stat().st_mtime + 1000
    os.utime(log, (later + 1, later + 1))               # as `git gc` would rewrite it
    head = w.root / ".git" / "FETCH_HEAD"
    head.write_text(head.read_text().replace("branch 'main'", "branch 'side'"))
    os.utime(head, (later + 1, later + 1))
    assert GN.evidence(w.root, "origin", "main", later) is None


# ---- nothing else contacts a remote --------------------------------------------------------

NETWORK_COMMANDS = {"fetch", "push", "pull", "clone", "ls-remote"}
RUNNERS = {"git", "_git", "_git_out", "run", "_run", "Popen", "check_output", "check_call"}


def _network_calls(source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", None))
            words = node.args if name in RUNNERS else []
        elif isinstance(node, ast.List) and node.elts \
                and getattr(node.elts[0], "value", None) == "git":
            words = node.elts
        else:
            continue
        found += [a.value for a in words
                  if isinstance(a, ast.Constant) and a.value in NETWORK_COMMANDS]
    return found


def test_only_git_net_and_the_local_fetches_contact_a_remote():
    for planted in ('git.git(root, "fetch", r)', 'x = ["git", "push", r]',
                    'subprocess.run(["git", "-C", d, "ls-remote"])', '_git("clone", url)'):
        assert _network_calls(planted)
    agentic = Path(GN.__file__).parent
    found = {(p.relative_to(agentic).as_posix(), word) for p in agentic.rglob("*.py")
             if p.name != "git_net.py" for word in _network_calls(p.read_text())}
    # all from local paths: a bundle, a cache folder and a job's checkout
    assert found == {("worker.py", "fetch"), ("worker.py", "clone"),
                     ("remote_personas.py", "fetch")}
