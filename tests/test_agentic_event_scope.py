"""SPEC-0863: `nw queue events` and `nw escalations list` show the session's project; the
conductor and a caller that is not an agent may ask for every project."""
import io
import json
import os
import subprocess
import sys
import threading

import pytest
from click.testing import CliRunner

import waits
from nightwright.agentic import cli_scope as CS
from nightwright.agentic import conductor_cost as CC
from nightwright.agentic import events as E
from nightwright.agentic import mailbox as M
from nightwright.agentic import postcheck as PC
from nightwright.agentic import store
from nightwright.cli import cli
from test_skills import REPO_SKILLS_DIR

pytestmark = pytest.mark.fast

PING = {"blocked": [], "parked": [], "stuck": [], "waiting": [], "ready_not_admitted": [],
        "counts": {}}
# the `by` of each seeded event is its name
OF_A = ["a-key", "a-campaign", "a-record", "a-sender"]
OF_B = ["b-key", "b-campaign", "b-record", "b-sender"]
HEALTH = ["health"]                                  # carries project Beta
NOBODY = ["ping"]
VIEW_A = OF_A + HEALTH
VIEW_B = OF_B + HEALTH
EVERY = OF_A + OF_B + HEALTH + NOBODY


@pytest.fixture(autouse=True)
def _no_identity(monkeypatch):
    for k in ("NW_EVENT_SCOPE", "NW_MAILBOX_ADDR", *CS.AGENT_VARS):
        monkeypatch.delenv(k, raising=False)


def _git(*args, cwd):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def _record(cfg, esc, project, by, **extra):
    d = store.agentic_dir(cfg) / "escalations"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{esc}.json").write_text(json.dumps(
        {"id": esc, "status": "open", "project": project, "by": by, "question": f"q {esc}?",
         "created": store.now_iso(), "options": [], **extra}))


@pytest.fixture
def world(tmp_path, monkeypatch):
    repos = {}
    for name in ("Alpha", "Beta", "other"):
        repos[name] = tmp_path / "repos" / name
        repos[name].mkdir(parents=True)
        _git("init", "-q", cwd=repos[name])
        _git("commit", "-q", "--allow-empty", "-m", "c", cwd=repos[name])
    repos["linked"] = tmp_path / "linked"
    _git("worktree", "add", "-q", str(repos["linked"]), "-b", "side", cwd=repos["Alpha"])
    outside = tmp_path / "outside"
    outside.mkdir()
    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
           "agentic": {"lease_ttl_s": 120}, "specs_dir": str(tmp_path),
           "outbox_targets": {n: {"repo_path": str(repos[n])} for n in ("Alpha", "Beta")}}
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.chdir(outside)
    for cid, project in (("SPEC-0901-20261201-aaaa", "Alpha"),
                         ("SPEC-0902-20261201-bbbb", "Beta")):
        store.create_campaign(cfg, {"id": cid, "spec_id": cid[:9], "project": project,
                                    "profile": "balanced", "state": "MERGED",
                                    "repo": {"base": "main"},
                                    "cost": {"total_usd": 0.0, "cap_usd": 10.0}})
    return type("World", (), {"cfg": cfg, "repos": repos, "outside": outside, "tmp": tmp_path,
                              "a": "SPEC-0901-20261201-aaaa", "b": "SPEC-0902-20261201-bbbb"})


def _seed(w):
    """Events of both projects, attributed in each of the four ways, one health event (of Beta)
    and one without a project; A and B events alternate."""
    cfg = w.cfg
    _record(cfg, "ESC-0001", "Alpha", "conductor")
    _record(cfg, "ESC-0002", "Beta", "conductor")
    for p, name, cid, esc in (("a", "Alpha", w.a, "ESC-0001"), ("b", "Beta", w.b, "ESC-0002")):
        E.append(cfg, "admitted", project=name, by=f"{p}-key")
        E.append(cfg, "admitted", campaign=cid, by=f"{p}-campaign")
        E.append(cfg, "escalation_answered", by=f"{p}-record",
                 data={"escalation_id": esc, "kind": "text", "summary": "s"})
        E.append(cfg, "message", by=f"{p}-sender",
                 data={"msg_id": "m", "from": f"steward:{name}", "kind": "info", "text": "t"})
    E.append(cfg, "runner_dead", project="Beta", by="health", data={"active": 1, "queued": 0})
    E.append(cfg, "conductor_ping", by="ping", data=PING)


def _run(*args, env=None):
    return CliRunner().invoke(cli, list(args), env=env)


def _bys(result):
    assert result.exit_code == 0, result.output
    return [e["by"] for e in json.loads(result.stdout)["events"]]


@pytest.fixture
def once(monkeypatch):
    """The watch and the follower make one pass and return."""
    watch, follow = E.watch, E.follow
    monkeypatch.setattr(E, "watch", lambda *a, **kw: watch(*a, stop=lambda: True, **kw))
    monkeypatch.setattr(E, "follow", lambda *a, **kw: follow(*a, stop=lambda: True, **kw))


def _lines(result):
    assert result.exit_code == 0, result.output
    return [json.loads(ln)["by"] for ln in result.stdout.splitlines()]


def _history(*args, **kw):
    return _bys(_run("queue", "events", *args, **kw))


def _watch(*args, **kw):
    return _lines(_run("queue", "events", "--follow", "--from-start", "--no-code-watch", *args,
                       **kw))


def _register(w, reader, sid):
    assert CC.record_session(w.cfg, reader, env={"CLAUDE_CODE_SESSION_ID": sid})


# ---- who is asking ------------------------------------------------------------------------

@pytest.mark.parametrize("caller", ["address", "registered", "checkout", "linked"])
def test_a_session_of_a_project_sees_it_and_the_health_events(world, monkeypatch, once, caller):
    _seed(world)
    if caller == "address":
        monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:alpha")
    elif caller == "registered":
        _register(world, "steward:Alpha", "s-a")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-a")
    else:
        monkeypatch.setenv("CLAUDECODE", "1")
        monkeypatch.chdir(world.repos["Alpha" if caller == "checkout" else "linked"])
    r = _run("queue", "events")
    assert sorted(_bys(r)) == sorted(VIEW_A)
    assert "Alpha" in r.stderr and "--all-projects" in r.stderr
    assert sorted(_watch()) == sorted(VIEW_A)


def test_a_steward_address_wins_over_the_checkout(world, monkeypatch, once):
    _seed(world)
    monkeypatch.chdir(world.repos["Beta"])
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    assert sorted(_history()) == sorted(VIEW_A)
    assert sorted(_watch()) == sorted(VIEW_A)


@pytest.mark.parametrize("var", [
    "CLAUDECODE", "CURSOR_AGENT", "CLAUDE_CODE_SESSION_ID", "CURSOR_CONVERSATION_ID",
    "PI_SESSION_ID", "NW_PERSONA", "NW_PERSONA_RUN", "NW_CAMPAIGN", "NW_RUN_ID"])
def test_each_agent_variable_makes_an_agent_session(world, monkeypatch, var):
    _seed(world)
    monkeypatch.chdir(world.repos["Alpha"])
    monkeypatch.setenv(var, "1")
    r = _run("queue", "events", "--all-projects")
    assert r.exit_code != 0 and r.stdout == "" and "Alpha" in r.stderr


def test_a_post_merge_command_check_reads_every_project(world, monkeypatch):
    _seed(world)
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Beta")        # the runner's own identity
    monkeypatch.setenv("CLAUDECODE", "1")
    env = PC._command_env(world.cfg, world.tmp / "checktmp")
    assert env["NW_EVENT_SCOPE"] == "all" and env["NW_MAILBOX_ADDR"] == "steward:Beta"
    monkeypatch.chdir(world.repos["linked"])
    r = _run("queue", "events", env=env)
    assert sorted(_bys(r)) == sorted(EVERY) and r.stderr == ""
    r = _run("queue", "events", "--all-projects", env=env)
    assert sorted(_bys(r)) == sorted(EVERY) and r.stderr == ""
    r = _run("queue", "events", "--project", "Alpha", env=env)    # as named, not refused
    assert sorted(_bys(r)) == sorted(VIEW_A) and r.stderr == ""
    r = _run("escalations", "list", "--json", env=env)
    assert r.exit_code == 0 and r.stderr == ""
    assert {e["id"] for e in json.loads(r.stdout)["escalations"]} == {"ESC-0001", "ESC-0002"}


@pytest.mark.parametrize("addr", ["human", "steward:Nope", "someone"])
def test_another_mailbox_address_falls_back_to_the_registered_session(world, monkeypatch, addr):
    _seed(world)
    _register(world, "steward:Alpha", "s-a")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-a")
    monkeypatch.setenv("NW_MAILBOX_ADDR", addr)
    assert sorted(_history()) == sorted(VIEW_A)


def test_a_project_registered_at_a_linked_worktree_is_its_repository(world, monkeypatch):
    world.cfg["outbox_targets"]["Alpha"] = {"repo_path": str(world.repos["linked"])}
    for name in ("Alpha", "linked"):
        monkeypatch.chdir(world.repos[name])
        assert CS.resolve(world.cfg).project == "Alpha"


def test_a_wrong_nw_checkout_hides_only_the_internal_project(world, monkeypatch):
    world.cfg["nw_checkout"] = str(world.outside)
    monkeypatch.chdir(world.repos["Beta"])
    assert CS.resolve(world.cfg).project == "Beta"
    monkeypatch.chdir(world.repos["other"])
    assert CS.resolve(world.cfg).project is None


def test_a_vanished_directory_is_no_project(world, monkeypatch):
    def gone():
        raise FileNotFoundError("cwd")

    monkeypatch.setattr(os, "getcwd", gone)
    assert CS.resolve(world.cfg).project is None


# ---- which events -------------------------------------------------------------------------

@pytest.mark.parametrize("etype", [
    "runner_dead", "lease_stale", "runner_journal_silent", "runner_draining",
    "runner_config_invalid", "temp_pressure", "temp_removed", "private_tmp_off", "worker_drained",
    "worker_updated", "worker_update_failed", "host_unreachable", "host_reachable",
    "host_cursor_reset", "code_changed", "code_reloaded", "usage_limit_started",
    "usage_limit_ended", "runner_behind"])
def test_health_types_are_in_every_view(world, etype):
    view = CS.View(world.cfg, CS.Scope(project="Alpha"))
    assert etype in E.EVENT_TYPES
    assert view({"type": etype, "project": "Beta", "data": {}})


@pytest.mark.parametrize("ev", [
    {"type": "conductor_ping", "data": {}}, {"type": "conductor_unresponsive", "data": {}},
    {"type": "admitted", "campaign": "SPEC-0999-20261201-gone"},
    {"type": "escalation_answered", "data": {"escalation_id": "ESC-0404"}},
    {"type": "escalation_answered", "data": {"escalation_id": None}},
    {"type": "message", "data": {"from": "conductor"}}])
def test_an_event_of_no_project_is_in_no_project_view(world, ev):
    assert not CS.View(world.cfg, CS.Scope(project="Alpha"))(ev)
    assert not CS.View(world.cfg, CS.Scope(project="Alpha", steward="steward:Alpha"))(ev)
    assert CS.View(world.cfg, CS.Scope())(ev)


def test_new_mail_without_a_campaign_belongs_to_a_steward(world, monkeypatch):
    sends = [("conductor", "steward:Alpha", "c2a"), ("steward:Beta", "steward:Alpha", "b2a"),
             ("steward:Beta", "conductor", "b2c"), ("human", "conductor", "h2c"),
             ("steward:Alpha", "human", "a2h")]
    for frm, to, text in sends:
        r = _run("mailbox", "send", "--from", frm, "--to", to, text)
        assert r.exit_code == 0, r.output
    every = E.read_since(world.cfg, 0)
    assert {e["data"]["text"]: e["project"] for e in every} == {
        "c2a": "Alpha", "b2a": "Alpha", "b2c": "Beta", "h2c": None}     # human mail: no event

    def texts(*args):
        r = _run("queue", "events", *args)
        assert r.exit_code == 0, r.output
        return [e["data"]["text"] for e in json.loads(r.stdout)["events"]]

    assert texts("--project", "Alpha") == ["c2a", "b2a"]
    assert texts("--project", "Beta") == ["b2c"]
    assert texts("--all-projects") == ["c2a", "b2a", "b2c", "h2c"]


def test_the_conductor_watch_skips_steward_mail_and_moves_past_it(world):
    E.cursor_set(world.cfg, "conductor", 0)
    M.send(world.cfg, to="conductor", frm="human", text="mine")
    M.send(world.cfg, to="steward:Alpha", frm="human", text="theirs")
    out = io.StringIO()
    assert E.follow(world.cfg, "conductor", out=out, poll_s=0, code_root=None,
                    stop=lambda: True) == 1
    assert "mine" in out.getvalue() and "theirs" not in out.getvalue()
    assert E.cursor_get(world.cfg, "conductor") == 2


def test_steward_mail_after_an_unacked_wake_does_not_commit_it(world):
    E.cursor_set(world.cfg, "conductor", 0)
    M.send(world.cfg, to="conductor", frm="human", text="mine")
    M.send(world.cfg, to="steward:Alpha", frm="human", text="theirs")
    assert E.follow(world.cfg, "conductor", out=io.StringIO(), poll_s=0, code_root=None,
                    uncommitted=True, replay_s=0, stop=lambda: True) == 1
    assert E.cursor_get(world.cfg, "conductor") == 0
    assert E.cursor_pending(world.cfg, "conductor") == 1


# ---- which scope --------------------------------------------------------------------------

REFUSED = [("queue", "events"), ("queue", "events", "--follow", "--no-code-watch"),
           ("queue", "events", "--follow", "--for", "helper", "--no-code-watch"),
           ("escalations", "list")]


@pytest.mark.parametrize("command", REFUSED)
@pytest.mark.parametrize("flags", [("--project", "Beta"), ("--all-projects",)])
@pytest.mark.parametrize("caller", ["steward", "registered", "checkout"])
def test_another_project_is_refused(world, monkeypatch, once, command, flags, caller):
    _seed(world)
    if caller == "steward":
        monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    elif caller == "registered":
        _register(world, "steward:Alpha", "s-a")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-a")
    else:
        monkeypatch.setenv("CLAUDECODE", "1")
        monkeypatch.chdir(world.repos["linked"])
    r = _run(*command, *flags)
    assert r.exit_code != 0 and r.stdout == ""
    assert "belongs to project Alpha" in r.stderr and "--campaign ID" in r.stderr
    assert "only the conductor" in r.stderr


def test_a_session_may_name_its_own_project(world, monkeypatch):
    _seed(world)
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    assert sorted(_history("--project", "ALPHA")) == sorted(VIEW_A)


@pytest.mark.parametrize("command", REFUSED)
def test_an_agent_without_a_project_must_name_one(world, monkeypatch, once, command):
    _seed(world)
    monkeypatch.setenv("CLAUDECODE", "1")
    for cwd in (world.outside, world.repos["other"]):
        monkeypatch.chdir(cwd)
        for flags in ((), ("--all-projects",)):
            r = _run(*command, *flags)
            assert r.exit_code != 0 and r.stdout == "" and "--project" in r.stderr, r.output
        r = _run(*command, "--project", "Alpha")
        assert r.exit_code == 0, r.output
    assert sorted(_history("--project", "Alpha")) == sorted(VIEW_A)


def test_conductor_and_non_agent_get_every_project(world, monkeypatch, once):
    _seed(world)
    for conductor in (False, True):
        if conductor:
            monkeypatch.setenv("NW_MAILBOX_ADDR", "conductor")
        for cwd in (world.outside, world.repos["Alpha"]):
            monkeypatch.chdir(cwd)
            assert sorted(_history("--all-projects")) == sorted(EVERY)
            assert sorted(_watch("--all-projects")) == sorted(EVERY)
            assert sorted(_history("--project", "Beta")) == sorted(VIEW_B)


def test_conductor_without_a_flag_gets_its_checkout_or_an_error(world, monkeypatch):
    _seed(world)
    _register(world, "conductor", "s-c")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-c")
    r = _run("queue", "events")
    assert r.exit_code != 0 and r.stdout == ""
    assert "--project" in r.stderr and "--all-projects" in r.stderr
    monkeypatch.chdir(world.repos["Beta"])
    assert sorted(_history()) == sorted(VIEW_B)


def test_non_agent_without_a_flag(world, monkeypatch, once):
    _seed(world)
    r = _run("queue", "events")
    assert sorted(_bys(r)) == sorted(EVERY) and r.stderr == ""
    assert sorted(_watch()) == sorted(EVERY)
    monkeypatch.chdir(world.repos["Alpha"])
    r = _run("queue", "events")
    assert sorted(_bys(r)) == sorted(VIEW_A) and r.stderr == ""     # stderr is not a terminal


def test_the_narrowed_line(monkeypatch):
    tty = type("Tty", (io.StringIO,), {"isatty": lambda self: True})()
    scope = CS.Scope(project="Alpha")
    assert scope.narrowed_note() is None
    monkeypatch.setattr(sys, "stderr", tty)
    assert "Alpha" in scope.narrowed_note() and "--all-projects" in scope.narrowed_note()
    assert CS.Scope().narrowed_note() is None
    assert CS.Scope(project="Alpha", agent=True, silent=True).narrowed_note() is None


def test_flag_errors(world):
    for command in (("queue", "events"), ("escalations", "list")):
        r = _run(*command, "--project", "Alpha", "--all-projects")
        assert r.exit_code == 2 and r.stdout == ""
        r = _run(*command, "--project", "Nope")
        assert r.exit_code != 0 and r.stdout == "" and "unknown project 'Nope'" in r.stderr
    for flags in (("--project", "Alpha"), ("--all-projects",)):
        r = _run("queue", "events", "--campaign", world.a, *flags)
        assert r.exit_code == 2 and r.stdout == ""
    r = _run("queue", "events", "--follow", "--for", "x", "--campaign", world.a)
    assert r.exit_code == 2
    r = _run("queue", "events", "--follow", "--for", "conductor", "--project", "Alpha")
    assert r.exit_code == 2


def test_campaign_reads_one_campaign_of_another_project(world, monkeypatch, once):
    _seed(world)
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    assert _history("--campaign", world.b) == ["b-campaign"]
    assert _watch("--campaign", world.b) == ["b-campaign"]


def test_tail_is_of_the_scoped_view(world, monkeypatch):
    _seed(world)
    for _ in range(3):
        E.append(world.cfg, "admitted", project="Beta", by="b-late")
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    assert _history("--tail", "2") == ["a-sender", "health"]
    assert _history("--tail", "2", "--type", "admitted") == ["a-key", "a-campaign"]


def test_a_steward_holds_the_events_of_questions_it_asked(world, monkeypatch):
    _record(world.cfg, "ESC-0003", "Beta", "steward:Alpha")
    _record(world.cfg, "ESC-0004", "Beta", "conductor", askers=["conductor", "steward:Alpha"])
    _record(world.cfg, "ESC-0005", "Beta", "conductor")
    for n in (3, 4, 5):
        E.append(world.cfg, "escalation_answered", project="Beta", by=f"e{n}",
                 data={"escalation_id": f"ESC-000{n}", "kind": "text", "summary": "s"})
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    assert _history() == ["e3", "e4"]


# ---- the helper watch ---------------------------------------------------------------------

def test_watch_applies_type_and_text(world, monkeypatch, once):
    _seed(world)
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    assert _watch("--type", "admitted") == ["a-key", "a-campaign"]
    r = _run("queue", "events", "--follow", "--from-start", "--no-code-watch", "--text",
             "--type", "admitted")
    assert r.exit_code == 0 and r.stdout.splitlines()[0].startswith("#1 admitted")
    assert len(r.stdout.splitlines()) == 2


def test_watch_starts_now_or_after_since(world, once):
    _seed(world)
    r = _run("queue", "events", "--follow", "--no-code-watch")
    assert r.exit_code == 0 and r.stdout == ""
    assert _lines(_run("queue", "events", "--follow", "--no-code-watch",
                       "--since", "8")) == ["health", "ping"]
    for flags in (("--tail", "1"), ("--ack", "1")):
        r = _run("queue", "events", "--follow", *flags)
        assert r.exit_code == 2 and r.stdout == ""


def test_watch_delivers_what_arrives_after_it_started(world):
    E.append(world.cfg, "admitted", project="Alpha", by="before")
    calls = []

    def stop():
        calls.append(1)
        if len(calls) == 1:
            E.append(world.cfg, "admitted", project="Alpha", by="after")
        return len(calls) > 1

    out = io.StringIO()
    assert E.watch(world.cfg, lambda ev: True, out=out, poll_s=0, code_root=None,
                   stop=stop) == 1
    assert json.loads(out.getvalue())["by"] == "after"


def test_watch_ends_with_the_code_changed_line(world, monkeypatch):
    change = {"from_sha": "a" * 40, "to_sha": "b" * 40, "paths": [], "skills_changed": []}
    monkeypatch.setattr(E.CW.Watcher, "poll", lambda self, now: change)
    out = io.StringIO()
    assert E.watch(world.cfg, lambda ev: False, out=out, poll_s=0, code_root=None) == 0
    assert json.loads(out.getvalue())["type"] == "code_changed"


def test_watch_returns_when_its_parent_goes(world, monkeypatch):
    calls = []
    monkeypatch.setattr(os, "getppid", lambda: 10 if not calls.append(1) and len(calls) == 1
                        else 11)
    assert E.watch(world.cfg, lambda ev: True, out=io.StringIO(), poll_s=30, code_root=None) == 0


def test_two_watches_run_beside_a_held_conductor_reader(world):
    """Real processes: the conductor lock is held here, by another process than the watches."""
    cfg = world.cfg
    (world.tmp / "config").mkdir(exist_ok=True)
    (world.tmp / "config" / "config.yaml").write_text(json.dumps(
        {"specs_dir": cfg["specs_dir"], "outbox_targets": cfg["outbox_targets"]}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("HERDR_")}
    env.update(NW_CONFIG_DIR=cfg["config_dir"], NW_DATA_DIR=cfg["data_dir"],
               PYTHONUNBUFFERED="1", CLAUDE_CODE_SESSION_ID="watch-sid")
    E.append(cfg, "admitted", project="Alpha", by="one")
    E.append(cfg, "admitted", project="Beta", by="two")
    argv = [sys.executable, "-m", "nightwright", "queue", "events", "--follow", "--from-start",
            "--poll", "0.1", "--no-code-watch"]
    procs, got, threads = [], [[], []], []
    with E.reader_lock(cfg, "conductor"):
        def reader_files():             # `sync`'s watchdog takes `conductor.cursor.lock`
            return {p.name: p.read_text() for p in E.cursors_dir(cfg).iterdir()
                    if p.name != "conductor.cursor.lock"}

        before = reader_files()
        try:
            for i, (cwd, extra) in enumerate((
                    (world.outside, {"NW_MAILBOX_ADDR": "steward:Alpha"}),
                    (world.repos["linked"], {}))):
                p = subprocess.Popen(argv, cwd=cwd, env={**env, **extra}, text=True,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     stdin=subprocess.DEVNULL)
                procs.append(p)
                t = threading.Thread(target=lambda p=p, lines=got[i]: lines.extend(
                    json.loads(ln)["by"] for ln in p.stdout), daemon=True)
                t.start()
                threads.append(t)
            assert waits.until(lambda: all(len(lines) == 1 for lines in got))
            E.append(cfg, "admitted", project="Alpha", by="three")
            assert waits.until(lambda: all(len(lines) == 2 for lines in got))
            assert all(p.poll() is None for p in procs)         # both still up, at once
        finally:
            for p in procs:
                p.kill()
                p.wait(timeout=30)
            for t in threads:
                waits.join(t)
        assert got == [["one", "three"], ["one", "three"]]
        assert reader_files() == before
    assert not CC._sessions_path(cfg).exists()


# ---- --follow --for -----------------------------------------------------------------------

def _follow(reader, *args, **kw):
    return _run("queue", "events", "--follow", "--for", reader, "--no-code-watch", "--all",
                "--from-start", *args, **kw)


def test_the_conductor_watch_delivers_every_project(world, monkeypatch, once):
    _seed(world)
    monkeypatch.setenv("CLAUDECODE", "1")        # hand-started: known by its checkout only
    monkeypatch.chdir(world.repos["Alpha"])
    r = _follow("conductor")
    assert sorted(_lines(r)) == sorted(EVERY) and r.stderr == ""
    r = _follow("conductor", "--all-projects")          # already what it delivers
    assert r.exit_code == 0, r.output


@pytest.mark.parametrize("how", ["address", "registered"])
def test_the_conductor_watch_is_refused_for_a_steward(world, monkeypatch, once, how):
    _seed(world)
    if how == "address":
        monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    else:
        _register(world, "steward:Alpha", "s-a")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-a")
    r = _follow("conductor")
    assert r.exit_code != 0 and r.stdout == "" and "steward:Alpha" in r.stderr
    assert E.reader_holder(world.cfg, "conductor") is None


def test_another_reader_is_scoped_and_its_cursor_moves_on(world, monkeypatch, once):
    _seed(world)
    E.append(world.cfg, "admitted", project="Beta", by="b-last")
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    E.cursor_set(world.cfg, "helper", 0)
    assert sorted(_lines(_follow("helper"))) == sorted(VIEW_A)
    assert E.cursor_get(world.cfg, "helper") == 11


# ---- usage limits, and types a view never shows (SPEC-0883) -------------------------------

LIMITS = ["limit-start", "limit-end"]


def _limits(cfg):
    """Both usage limit events and a `temp_pressure`, none with a project."""
    data = {k: None for k in E.EVENT_TYPES["usage_limit_ended"]}
    E.append(cfg, "usage_limit_started", by="limit-start", data=data)
    E.append(cfg, "usage_limit_ended", by="limit-end", data=data)
    E.append(cfg, "temp_pressure", by="temp",
             data={k: None for k in E.EVENT_TYPES["temp_pressure"]})


@pytest.mark.parametrize("types", [
    (), ("usage_limit_started", "usage_limit_ended", "temp_pressure")])
def test_a_project_view_holds_usage_limits_and_temp_pressure(world, monkeypatch, once, types):
    _limits(world.cfg)
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    flags = [a for t in types for a in ("--type", t)]
    r = _run("queue", "events", *flags)
    assert _bys(r) == [*LIMITS, "temp"]
    assert "never shows" not in r.stderr
    r = _run("queue", "events", "--follow", "--from-start", "--no-code-watch", *flags)
    assert _lines(r) == [*LIMITS, "temp"]
    assert "never shows" not in r.stderr


def test_a_scoped_reader_receives_both_usage_limit_events(world, monkeypatch, once):
    _limits(world.cfg)
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    E.cursor_set(world.cfg, "helper", 0)
    r = _follow("helper", "--type", "usage_limit_started", "--type", "usage_limit_ended")
    assert _lines(r) == LIMITS and "never shows" not in r.stderr


def test_a_campaign_view_holds_no_usage_limit_event(world, once):
    _limits(world.cfg)
    E.append(world.cfg, "admitted", campaign=world.a, by="mine")
    assert _history("--campaign", world.a) == ["mine"]
    assert _watch("--campaign", world.a) == ["mine"]


def _never(result):
    return [ln for ln in result.stderr.splitlines() if "never shows" in ln]


def test_a_type_a_project_view_never_shows_is_said_to_a_script(world):
    _seed(world)
    r = _run("queue", "events", "--project", "Alpha", "--type", "conductor_ping",
             "--type", "admitted")
    assert _bys(r) == ["a-key", "a-campaign"]               # not an agent, no terminal
    assert r.stderr.splitlines() == [
        "--type conductor_ping: project Alpha's view never shows it (only --all-projects does, "
        "for the conductor or a caller that is not an agent)"]


def test_the_line_follows_the_narrowed_line(world, monkeypatch):
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    r = _run("queue", "events", "--type", "conductor_ping")
    lines = r.stderr.splitlines()
    assert len(lines) == 2 and "showing project Alpha only" in lines[0]
    assert "never shows it" in lines[1]


@pytest.mark.parametrize("types, line", [
    (("usage_limit_started", "temp_pressure"),
     "--type usage_limit_started, temp_pressure: --campaign never shows them "
     "(it shows that campaign's events only)"),
    (("worker_update_failed", "gate_job"),
     "--type worker_update_failed, gate_job: --campaign never shows them "
     "(it shows that campaign's events only)"),
    (("admitted", "usage_limit_started", "usage_limit_started"),
     "--type usage_limit_started: --campaign never shows it "
     "(it shows that campaign's events only)")])
def test_a_campaign_view_names_the_types_it_never_shows(world, once, types, line):
    flags = [a for t in types for a in ("--type", t)]
    for extra in ((), ("--follow", "--no-code-watch")):
        r = _run("queue", "events", "--campaign", world.a, *flags, *extra)
        assert r.exit_code == 0, r.output
        assert r.stderr.splitlines() == [line]


def test_a_project_view_says_host_mail_rejected_is_never_shown(world):
    r = _run("queue", "events", "--project", "Alpha", "--type", "host_mail_rejected")
    assert r.exit_code == 0 and "--type host_mail_rejected:" in r.stderr
    assert len(_never(r)) == 1


@pytest.mark.parametrize("view, etype", [
    *(("project", t) for t in sorted(CS.NEVER_IN_PROJECT)),
    *(("campaign", t) for t in sorted(CS.NEVER_IN_CAMPAIGN))])
def test_every_type_a_view_never_shows_gets_the_line(world, view, etype):
    assert etype in E.EVENT_TYPES
    flags = ("--project", "Alpha") if view == "project" else ("--campaign", world.a)
    r = _run("queue", "events", *flags, "--type", etype)
    assert r.exit_code == 0, r.output
    assert len(_never(r)) == 1 and f"--type {etype}:" in r.stderr
    if view == "project":
        assert etype not in CS.HEALTH_TYPES


def test_the_never_shown_sets():
    assert CS.NEVER_IN_PROJECT == {
        "conductor_ping", "conductor_unresponsive", "orders_unconfirmed", "host_mail_rejected",
        "conductor_role_taken"}
    assert CS.NEVER_IN_CAMPAIGN - CS.NEVER_IN_PROJECT == set("""runner_dead lease_stale
        runner_journal_silent runner_draining runner_config_invalid temp_pressure temp_removed private_tmp_off
        usage_limit_started usage_limit_ended worker_drained worker_updated worker_update_failed
        host_unreachable host_reachable host_cursor_reset launch_stale sentinel cadence gate_job
        red_main red_main_cleared red_main_fix_opened order_live runner_behind""".split())
    assert CS.NEVER_IN_PROJECT <= CS.NEVER_IN_CAMPAIGN


@pytest.mark.parametrize("reader", [(), ("--for", "helper", "--all")])
def test_a_watch_prints_the_line_once(world, monkeypatch, reader):
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    watch, follow, passes = E.watch, E.follow, []

    def twice():
        passes.append(1)
        return len(passes) > 1

    monkeypatch.setattr(E, "watch", lambda *a, **kw: watch(*a, stop=twice, **kw))
    monkeypatch.setattr(E, "follow", lambda *a, **kw: follow(*a, stop=twice, **kw))
    r = _run("queue", "events", "--follow", *reader, "--no-code-watch", "--poll", "0",
             "--type", "conductor_ping")
    assert r.exit_code == 0, r.output
    assert len(passes) > 1 and len(_never(r)) == 1


def test_no_line_where_the_view_can_show_the_types(world, monkeypatch, once):
    ping = ("--type", "conductor_ping")
    for flags in (("--all-projects",), ()):                 # not an agent, outside a checkout
        for extra in ((), ("--follow", "--no-code-watch")):
            r = _run("queue", "events", *flags, *ping, *extra)
            assert r.exit_code == 0 and r.stderr == "", r.output
    r = _follow("conductor", *ping)
    assert r.exit_code == 0 and r.stderr == "", r.output
    r = _run("queue", "events", "--project", "Alpha")       # no --type
    assert r.exit_code == 0 and r.stderr == ""
    r = _run("queue", "events", "--project", "Alpha", "--type", "usage_limit_started",
             "--type", "temp_pressure")
    assert r.exit_code == 0 and r.stderr == ""
    env = PC._command_env(world.cfg, world.tmp / "checktmp")
    for flags in (("--project", "Alpha"), ("--campaign", world.a)):
        for extra in ((), ("--follow", "--no-code-watch")):
            r = _run("queue", "events", *flags, *ping, *extra, env=env)
            assert r.exit_code == 0 and r.stderr == "", r.output


# ---- escalations list ---------------------------------------------------------------------

def test_escalations_list_is_scoped_and_counts_the_hidden(world, monkeypatch):
    _record(world.cfg, "ESC-0001", "Alpha", "conductor")
    _record(world.cfg, "ESC-0002", "Beta", "conductor")
    _record(world.cfg, "ESC-0003", "Beta", "steward:Alpha")
    _record(world.cfg, "ESC-0004", "Beta", "conductor", askers=["conductor", "steward:Alpha"])
    _record(world.cfg, "ESC-0005", None, "conductor")

    def listed(*args):
        r = _run("escalations", "list", "--json", *args)
        assert r.exit_code == 0, r.output
        return sorted(e["id"][-1] for e in json.loads(r.stdout)["escalations"]), r.stderr

    assert listed() == (["1", "2", "3", "4", "5"], "")
    assert listed("--project", "Beta")[0] == ["2", "3", "4"]
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Alpha")
    ids, err = listed()
    assert ids == ["1", "3", "4"] and "2 escalation(s) hidden" in err and "Alpha" in err
    r = _run("escalations", "list")
    assert "ESC-0003" in r.stdout and "ESC-0002" not in r.stdout
    assert "2 escalation(s) hidden" in r.stderr
    monkeypatch.delenv("NW_MAILBOX_ADDR")
    monkeypatch.setenv("CLAUDECODE", "1")             # not a steward: no asked records
    monkeypatch.chdir(world.repos["Alpha"])
    ids, err = listed()
    assert ids == ["1"] and "4 escalation(s) hidden" in err
    monkeypatch.setenv("NW_MAILBOX_ADDR", "conductor")
    assert listed("--all-projects") == (["1", "2", "3", "4", "5"], "")
    monkeypatch.delenv("NW_MAILBOX_ADDR")
    monkeypatch.delenv("CLAUDECODE")                    # not an agent, in Alpha's checkout
    assert listed() == (["1"], "")
    assert listed("--all-projects") == (["1", "2", "3", "4", "5"], "")


# ---- skills -------------------------------------------------------------------------------

def _skill(name):
    return " ".join((REPO_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8").split())


def test_the_skills_name_the_watch_and_forbid_polling():
    for name in ("nw-steward", "nw-orient", "nw-conduct"):
        text = _skill(name)
        assert "nw queue events --follow --text" in text, name
        assert "--campaign <id>" in text, name
        assert "not poll `nw queue events --since`" in text.replace("Do not", "not").replace(
            "does not", "not"), name


def test_the_steward_arms_its_monitor_before_reading_escalations():
    text = _skill("nw-steward")
    arm = text.index("Arm the Monitor** on `nw mailbox follow --to steward:<Project>`")
    assert arm < text.index("nw escalations list --unapplied")
    assert "not Claude Code" in text
    assert "NW_MAILBOX_ADDR=steward:<Project> nw escalations list" in text


def test_the_conductor_skill_reads_every_project():
    text = _skill("nw-conduct")
    arm = text.index("**Arm the Monitor** on `nw queue events --follow --for conductor`")
    assert arm < text.index("nw escalations list --unapplied --all-projects")
    assert "`nw escalations list --json`" not in text
    assert "`--all-projects` on your `nw queue events` history reads" in text
    assert "A conductor that is not Claude Code" in text
    assert "with `NW_MAILBOX_ADDR=conductor`" in text
    assert "In Claude Code, never prefix a command with `NW_MAILBOX_ADDR=" in text
