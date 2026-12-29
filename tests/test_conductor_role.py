"""SPEC-0888: one session holds the conductor's role; older holders are refused."""
import datetime as dt
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

import nightwright.cli as NW
from nightwright.agentic import brief as BR
from nightwright.agentic import cli_conduct as CCD
from nightwright.agentic import cli_mailbox as CM
from nightwright.agentic import conductor_cost as CC
from nightwright.agentic import conductor_role as CR
from nightwright.agentic import dry_projects as DP
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import lease as L
from nightwright.agentic import mailbox as M
from nightwright.agentic import queue as Q
from nightwright.agentic import quiet as QT
from nightwright.agentic import restart as RS
from nightwright.agentic import runner_jobs as RJ
from nightwright.agentic import runner_unit as RU
from nightwright.agentic import steward_wake as SW
from nightwright.agentic import store as S

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
A, B, C = "aaaaaaaa-1111", "bbbbbbbb-2222", "cccccccc-3333"
CID = "SPEC-0001-20261229-aaaa"


def env_of(sid):
    return {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": sid}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    for key in ("HERDR_ENV", "HERDR_PANE_ID", "HERDR_SOCKET_PATH", "CLAUDE_PID",
                E.RESUME_ENV, L.HANDOVER_ENV):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "cfg").mkdir()
    (tmp_path / "cfg" / "mappings.yaml").write_text("{}\n")
    conf = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
            "outbox_targets": {"Demo": {"repo_path": str(tmp_path)}}, "project_axis": "bucket",
            "specs_dir": str(tmp_path / "specs"), "escalations": {"notify": "none"},
            "agentic": {}}
    monkeypatch.setattr(NW, "load_config", lambda: conf)
    return conf


@pytest.fixture
def session(monkeypatch):
    """Act as the agent session `sid`; None: a person at a terminal."""
    def act(sid, **more):
        for key in CR.RUNNER_DROP:
            monkeypatch.delenv(key, raising=False)
        if sid is not None:
            for key, value in {**env_of(sid), **more}.items():
                monkeypatch.setenv(key, value)
        else:
            for key, value in more.items():
                monkeypatch.setenv(key, value)
    return act


def run(*args):
    return CliRunner().invoke(NW.cli, list(args))


def events_of(cfg, type_=CR.EVENT):
    return E.read_since(cfg, 0, types=[type_])


def take(cfg, sid):
    return CR.take(cfg, env_of(sid))


def campaign(cfg):
    S.create_campaign(cfg, {"id": CID, "spec_id": "SPEC-0001", "project": "Demo",
                            "state": "QUEUED", "priority": 3})


def snapshot(cfg):
    return {p.name: p.read_bytes() for p in S.campaign_dir(cfg, CID).iterdir() if p.is_file()}


def refused(res) -> bool:
    return res.exit_code == 1 and "refused: the conductor role" in res.output


def add_events(cfg, n=2):
    return [E.append(cfg, "admitted", campaign=f"c{i}")["id"] for i in range(n)]


def printed(buf):
    return [json.loads(line) for line in buf.getvalue().splitlines()]


def follow(cfg, *, hooks=(), **kw):
    """Run the conductor's follower; `hooks` run one per poll, then it is stopped."""
    out, todo = io.StringIO(), list(hooks)

    def stop():
        if not todo:
            return True
        todo.pop(0)()
        return False

    E.follow(cfg, "conductor", out=out, stop=stop, poll_s=0.01, code_root=None,
             uncommitted=True, **kw)
    return printed(out)


# ---- taking ---------------------------------------------------------------------------------

def test_take_numbers_upward_also_after_the_file_is_removed(cfg, session):
    session(A)
    res = run("queue", "conductor-take", "--reason", "asked")
    assert res.exit_code == 0 and "number 1" in res.output
    rec = json.loads(CR.role_path(cfg).read_text())
    assert (rec["term"], rec["session_id"], rec["runner"]) == (1, A, "claude")
    assert rec["host"] and rec["since"]
    [first] = events_of(cfg)
    assert first["data"]["previous"] is None and first["data"]["reason"] == "asked"

    session(B)
    assert run("queue", "conductor-take").exit_code == 0
    second = events_of(cfg)[-1]["data"]
    assert second["term"] == 2
    assert second["previous"] == {"term": 1, "session_id": A, "since": rec["since"]}

    CR.role_path(cfg).unlink()
    assert take(cfg, A)[0]["term"] == 3
    assert [(r["session_id"], r["source"]) for r in CC.sessions(cfg)] == [(A, "take"),
                                                                         (B, "take")]


def test_take_locks_the_events_before_the_cursor(cfg, monkeypatch):
    """`events.sync` holds events.lock while it takes the cursor lock: the other order would
    deadlock the two."""
    taken, real = [], E._locked
    monkeypatch.setattr(E, "_locked",
                        lambda path, *a, **kw: taken.append(path.name) or real(path, *a, **kw))
    take(cfg, A)
    assert taken == ["role.lock", "events.lock", "conductor.cursor.lock"]


def test_take_by_the_holder_changes_nothing(cfg, session):
    session(A)
    assert run("queue", "conductor-take").exit_code == 0
    before = CR.role_path(cfg).read_bytes()
    res = run("queue", "conductor-take")
    assert res.exit_code == 0 and "already holds" in res.output and "number 1" in res.output
    assert CR.role_path(cfg).read_bytes() == before and len(events_of(cfg)) == 1


def test_take_without_a_session_id_writes_nothing(cfg, session):
    session(None)
    res = run("queue", "conductor-take")
    assert res.exit_code == 1 and "no session id" in res.output
    assert not CR.role_path(cfg).exists() and not events_of(cfg)


@pytest.mark.parametrize("damage", ["{", "[]", '{"term": "2", "session_id": "x"}',
                                    '{"term": 2}'])
def test_an_unreadable_record_refuses_conductors_until_taken_again(cfg, session, damage):
    take(cfg, A)
    CR.role_path(cfg).write_text(damage)
    for env, actor in ((env_of(A), "human"), (env_of(C), "conductor")):
        with pytest.raises(CR.Refused, match="cannot be read.*conductor-take"):
            CR.check(cfg, env, actor)
    CR.check(cfg, env_of(C), "human")
    CR.check(cfg, env_of(A), "steward:Demo")
    CR.check(cfg, {}, "conductor")
    assert CR.status(cfg, env_of(A)) == {"unreadable": True}
    assert "cannot be read" in CR.status_line(CR.status(cfg, env_of(A)))
    assert take(cfg, C)[0]["term"] == 2
    CR.check(cfg, env_of(C), "conductor")


def test_only_a_followers_claim_survives_a_failed_session_record(cfg, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(CC, "record_session", boom)
    assert CR.take(cfg, env_of(A), only_if_free=True)[1] is True
    with pytest.raises(OSError, match="disk full"):
        CR.take(cfg, env_of(B))


def test_take_names_no_pid_when_the_follower_lets_go_in_time(cfg, session, monkeypatch):
    session(B)
    lock = E.reader_lock(cfg, "conductor")
    lock.__enter__()
    held = [lock]
    monkeypatch.setattr(CR.time, "sleep",
                        lambda s: held and held.pop().__exit__(None, None, None))
    res = run("queue", "conductor-take")
    assert res.exit_code == 0 and "number 1" in res.output and "stop pid" not in res.output
    assert not held


def test_a_follower_without_a_session_id_leaves_once_the_role_is_taken(cfg, session):
    session(None, NW_CAMPAIGN="x")
    seen = follow(cfg, hooks=[lambda: take(cfg, B), lambda: None])
    assert seen[-1]["type"] == "role_lost" and seen[-1]["session_id"] == B


def test_a_first_claim_never_takes_a_held_role(cfg):
    take(cfg, A)                                # taken between the command's check and the lock
    with pytest.raises(CR.Refused, match="held by session aaaaaaaa"):
        CR.take(cfg, env_of(C), only_if_free=True)
    assert CR.read(cfg)["session_id"] == A and len(events_of(cfg)) == 1


def test_take_reports_the_follower_that_keeps_the_reader_lock(cfg, session, monkeypatch):
    monkeypatch.setattr(CR, "FOLLOWER_WAIT_S", 0.05)
    session(B)
    with E.reader_lock(cfg, "conductor"):
        res = run("queue", "conductor-take")
    assert res.exit_code == 0 and f"stop pid {os.getpid()}" in res.output


# ---- refusals -------------------------------------------------------------------------------

def test_the_old_holders_ack_is_refused_and_names_the_new_one(cfg, session):
    take(cfg, A)
    ids = add_events(cfg)
    rec = take(cfg, B)[0]
    session(A)
    res = run("queue", "events", "--ack", str(ids[-1]), "--for", "conductor")
    assert refused(res)
    for part in (B[:8], rec["host"], "(number 2)", rec["since"][:16].replace("T", " ")):
        assert part in res.output
    assert E.cursor_get(cfg, "conductor") == 0
    with pytest.raises(CR.Refused):             # also below the command line
        E.commit_ack(cfg, "conductor", ids[-1])
    with pytest.raises(CR.Refused):
        E.cursor_note_pending(cfg, "conductor", ids[-1])
    assert E.cursor_get(cfg, "conductor") == 0 and E.cursor_pending(cfg, "conductor") is None
    E.commit_ack(cfg, "somebody", ids[-1])      # other readers are nobody's role
    session(B)
    assert run("queue", "events", "--ack", str(ids[-1]), "--for", "conductor").exit_code == 0
    assert E.cursor_get(cfg, "conductor") == ids[-1]


@pytest.mark.parametrize("extra,by", [({}, ["--by", "conductor"]),
                                      ({"NW_MAILBOX_ADDR": "conductor"}, []),
                                      ({}, ["--by", "human"]), ({}, [])])
def test_the_old_holder_is_refused_queue_writes(cfg, session, extra, by):
    campaign(cfg)
    take(cfg, A)
    take(cfg, B)
    before = snapshot(cfg)
    session(A, **extra)
    assert refused(run("queue", "prioritize", CID, "1", "--yes", *by))
    assert snapshot(cfg) == before
    session(B, **extra)
    res = run("queue", "prioritize", CID, "1", "--yes", *by)
    assert res.exit_code == 0, res.output
    assert S.read_state(cfg, CID)["priority"] == 1


def test_the_old_holder_is_refused_a_summary_write(cfg, session):             # SPEC-0906
    take(cfg, A)
    take(cfg, B)
    session(A)
    assert refused(run("queue", "summaries", "write"))
    assert run("queue", "summaries").exit_code == 0             # reading is open
    session(B)
    res = run("queue", "summaries", "write")
    assert res.exit_code == 0, res.output


def test_other_sessions_and_stewards(cfg, session):
    campaign(cfg)
    take(cfg, A)
    session(C)
    assert refused(run("queue", "prioritize", CID, "1", "--by", "conductor", "--yes"))
    assert S.read_state(cfg, CID)["priority"] == 3
    assert run("queue", "prioritize", CID, "1", "--by", "human", "--yes").exit_code == 0
    take(cfg, B)                                # A was conductor before
    session(A)
    res = run("queue", "prioritize", CID, "2", "--by", "steward:Demo", "--yes")
    assert res.exit_code == 0, res.output
    assert S.read_state(cfg, CID)["priority"] == 2
    session(A, NW_MAILBOX_ADDR="steward:Demo")
    assert run("queue", "prioritize", CID, "4", "--yes").exit_code == 0


def test_a_person_is_never_refused(cfg, session):
    campaign(cfg)
    take(cfg, A)
    ids = add_events(cfg)
    session(None)
    assert run("queue", "prioritize", CID, "1", "--by", "conductor", "--yes").exit_code == 0
    assert run("queue", "events", "--ack", str(ids[-1]), "--for", "conductor").exit_code == 0
    assert run("mailbox", "send", "--to", "human", "--from", "conductor", "hi").exit_code == 0
    session(None, NW_MAILBOX_ADDR="conductor")
    assert run("queue", "prioritize", CID, "2", "--yes").exit_code == 0


def test_mailbox_and_event_commands_resolve_the_actor(cfg, session):
    take(cfg, A)
    session(C)
    assert refused(run("mailbox", "send", "--to", "human", "--from", "conductor", "hi"))
    assert refused(run("mailbox", "follow", "--to", "conductor"))
    assert refused(run("queue", "events", "--follow", "--for", "conductor"))
    assert not M.read_inbox(cfg, "human")
    assert run("mailbox", "send", "--to", "conductor", "--from", "human", "hi").exit_code == 0
    assert run("mailbox", "list", "--to", "conductor").exit_code == 0
    take(cfg, B)
    session(A)                                  # a former conductor still reads
    assert run("queue", "events", "--check-restart").exit_code == 0
    assert "refused" not in run("queue", "events", "--tail", "1").output
    assert "refused" not in run("queue", "conductor-brief").output
    assert refused(run("mailbox", "send", "--to", "human", "--from", "human", "hi"))


def test_free_role_behaves_as_before(cfg, session):
    campaign(cfg)
    ids = add_events(cfg)
    session(C)
    assert run("queue", "prioritize", CID, "1", "--by", "conductor", "--yes").exit_code == 0
    assert run("queue", "events", "--ack", str(ids[-1]), "--for", "conductor").exit_code == 0
    assert not CR.role_path(cfg).exists() and CR.status(cfg, env_of(C)) is None


def test_queue_quiet_is_checked_only_when_it_changes_a_mark(cfg, session):
    """SPEC-0901: the bare listing writes nothing; setting and `--off` are queue writes."""
    take(cfg, A)
    take(cfg, B)
    for sid, extra in ((A, {}), (C, {"NW_MAILBOX_ADDR": "conductor"})):
        session(sid, **extra)
        res = run("queue", "quiet")
        assert res.exit_code == 0, res.output
        assert refused(run("queue", "quiet", "Demo"))
        assert not DP.store_path(cfg).exists()
    session(A, NW_MAILBOX_ADDR="steward:Demo")
    res = run("queue", "quiet", "Demo")
    assert res.exit_code == 0, res.output
    assert DP.load(cfg)["quiet"]["Demo"]["by"] == "steward:Demo"
    session(A, NW_MAILBOX_ADDR="conductor")
    assert refused(run("queue", "quiet", "Demo", "--off"))
    assert set(DP.load(cfg)["quiet"]) == {"Demo"}
    session(A, NW_MAILBOX_ADDR="steward:Demo")
    assert run("queue", "quiet", "Demo", "--off").exit_code == 0
    assert DP.load(cfg)["quiet"] == {}


def test_every_command_is_guarded_or_open():
    found = {path for path, _ in CR.leaves(NW.cli)}
    assert found - CR.GUARDED - CR.OPEN == set()
    assert (CR.GUARDED | CR.OPEN) - found == set()
    assert not CR.GUARDED & CR.OPEN
    assert {"queue conductor-take", "queue runner-job", "mailbox wake",
            "queue conductor-guard", "projects config", "hosts check"} <= CR.OPEN
    assert {"queue events", "queue run", "mailbox follow", "queue merge"} <= CR.GUARDED


def test_commands_are_wrapped_once_and_the_guard_loads_nothing():
    code = """
import sys, click
from nightwright.cli import cli, projects_group
from nightwright.agentic import conductor_role as CR

def wraps(cmd):
    n, f = 0, cmd.callback
    while f is not None:
        n += f.__code__.co_name == "checked" and f.__code__.co_filename == CR.__file__
        f = getattr(f, "__wrapped__", None)
    return n

assert "nightwright.agentic.queue" not in sys.modules
idea = cli.commands["idea"]
assert wraps(cli.commands["add"]) == 1 and wraps(idea.commands["capture"]) == 1
assert "nightwright.agentic.queue" not in sys.modules
ctx = click.Context(cli)
queue = cli.get_command(ctx, "queue")
assert "nightwright.agentic.queue" in sys.modules
config = projects_group.get_command(ctx, "config")
CR.guard(cli)
assert wraps(queue.commands["park"]) == 1 and wraps(queue.commands["list"]) == 0
assert wraps(cli.commands["add"]) == 1 and wraps(idea.commands["capture"]) == 1
assert wraps(projects_group.commands["init"]) == 1 and wraps(config) == 0
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_commands_that_act_as_conductor_by_default(cfg, session):
    campaign(cfg)
    take(cfg, A)
    session(C)
    escalate = ("queue", "escalate", CID, "--question", "which way?", "--yes")
    before = snapshot(cfg)
    assert refused(run(*escalate))
    assert snapshot(cfg) == before and not ESC.open_live(cfg)
    assert not M.read_inbox(cfg, "human")
    res = run(*escalate, "--from", "human")
    assert res.exit_code == 0, res.output
    [rec] = ESC.open_live(cfg)
    withdraw = ("escalations", "withdraw", rec["id"], "--reason", "settled", "--yes")
    assert refused(run(*withdraw))
    assert [e["id"] for e in ESC.open_live(cfg)] == [rec["id"]]
    res = run(*withdraw, "--from", "human")
    assert res.exit_code == 0, res.output
    assert not ESC.open_live(cfg)


def test_queue_merge_is_checked_as_its_by(cfg, session):
    """`queue merge --by` arrives as `requested_by`."""
    take(cfg, A)
    session(C)
    assert refused(run("queue", "merge", "some-branch", "--by", "conductor", "--yes"))
    assert S.list_campaigns(cfg) == []


# ---- followers ------------------------------------------------------------------------------

def test_a_first_follower_claims_the_free_role_once_it_has_the_lock(cfg, session):
    session(A)
    with E.reader_lock(cfg, "conductor"):
        with pytest.raises(ValueError, match="already followed"):
            follow(cfg)
    assert CR.read(cfg) is None
    assert follow(cfg) == []
    assert CR.read(cfg)["session_id"] == A
    assert events_of(cfg)[-1]["data"]["reason"] == "first follower"
    assert [(r["session_id"], r["source"]) for r in CC.sessions(cfg)] == [(A, "follower")]


def test_a_cursor_session_that_claimed_by_following_was_conductor(cfg, session):
    session(None, CURSOR_CONVERSATION_ID="cur-1")
    follow(cfg)
    assert CR.read(cfg)["runner"] == "cursor"
    take(cfg, B)
    with pytest.raises(CR.Refused):
        CR.check(cfg, {"CURSOR_CONVERSATION_ID": "cur-1"}, "human")


@pytest.mark.parametrize("sid", [None, "no-id"])
def test_a_follower_without_a_session_id_or_person_claims_nothing(cfg, session, sid):
    session(None, **({"NW_CAMPAIGN": "x"} if sid else {}))
    assert follow(cfg) == []
    assert CR.read(cfg) is None


def test_the_old_follower_leaves_and_the_new_one_gets_what_was_not_acked(cfg, session):
    session(A)
    ids = []
    seen = follow(cfg, hooks=[lambda: ids.extend(add_events(cfg)), lambda: take(cfg, B),
                              lambda: None, lambda: None])
    assert [e.get("id") for e in seen[:-1]] == ids
    lost = seen[-1]
    rec = CR.read(cfg)
    assert lost == {"type": "role_lost", "term": 2, "session_id": B, "since": rec["since"]}
    assert E.cursor_get(cfg, "conductor") < ids[0]
    assert E.reader_holder(cfg, "conductor") is None
    with pytest.raises(CR.Refused):
        follow(cfg)
    session(B)
    got = follow(cfg)
    assert [e["id"] for e in got] == ids        # and no wake for its own take


def test_a_lost_role_stops_the_cursor_of_a_follower_that_advances(cfg, session):
    session(A)
    out = io.StringIO()

    def stop():
        add_events(cfg)
        return False

    calls = []

    def accept(ev):                             # the takeover lands between read and advance
        if not calls:
            take(cfg, B)
        calls.append(ev)
        return False

    E.follow(cfg, "conductor", out=out, stop=stop, poll_s=0.01, code_root=None, accept=accept)
    assert [e["type"] for e in printed(out)] == ["role_lost"]
    assert E.cursor_get(cfg, "conductor") < calls[0]["id"]


def test_a_takeover_between_print_and_pending_ends_the_follower(cfg, session):
    session(A)
    take(cfg, A)

    class Out(io.StringIO):
        def write(self, text):
            if '"admitted"' in text:
                take(cfg, B)
            return super().write(text)

    out = Out()
    E.follow(cfg, "conductor", out=out, stop=lambda: add_events(cfg, 1) and False, poll_s=0.01,
             code_root=None, uncommitted=True)
    assert [e["type"] for e in printed(out)] == ["admitted", "role_lost"]
    assert E.cursor_pending(cfg, "conductor") is None


def test_a_persons_follower_never_loses_the_role(cfg, session):
    take(cfg, A)
    session(None)
    seen = follow(cfg, hooks=[lambda: take(cfg, B), lambda: None])
    assert [e["type"] for e in seen] == [CR.EVENT]


def test_a_follower_restarted_after_a_takeover_says_role_lost(cfg, session, monkeypatch):
    """Through the command line, as `os.execv` starts it: the command check must let it pass."""
    take(cfg, A)
    ids = add_events(cfg)
    take(cfg, B)
    session(A)
    monkeypatch.setattr(CCD, "_herdr_supervisor", lambda cfg: None)
    d = E.cursors_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / "conductor.lock", os.O_RDWR | os.O_CREAT, 0o644)
    args = ("queue", "events", "--follow", "--for", "conductor", "--ack", str(ids[-1]),
            "--no-code-watch")
    monkeypatch.setenv(E.RESUME_ENV, f"conductor:{fd}:0")
    res = run(*args)
    assert res.exit_code == 0, res.output
    assert [json.loads(x)["type"] for x in res.output.splitlines()] == ["role_lost"]
    assert E.cursor_get(cfg, "conductor") == 0
    assert E.reader_holder(cfg, "conductor") is None
    assert refused(run(*args))                  # not a restart: the command check refuses
    monkeypatch.setenv(E.RESUME_ENV, "steward:Demo:5:0")        # another reader's restart
    assert refused(run(*args))


def test_a_restarted_mailbox_follower_says_role_lost(cfg, session, monkeypatch):
    take(cfg, A)
    take(cfg, B)
    M.send(cfg, to="conductor", frm="human", text="for B", kind="info")
    session(A)
    args = ("mailbox", "follow", "--to", "conductor", "--no-code-watch")
    monkeypatch.setenv(E.RESUME_ENV, "mailbox:conductor:0:0")
    res = run(*args)
    assert res.exit_code == 0, res.output
    assert [json.loads(x)["type"] for x in res.output.splitlines()] == ["role_lost"]
    assert E.cursor_get(cfg, "mailbox:conductor") == 0
    assert E.RESUME_ENV not in os.environ       # no child inherits it
    assert E.reader_holder(cfg, "mailbox:conductor") is None
    assert refused(run(*args))


@pytest.mark.parametrize("fails", [False, True])
def test_the_mailbox_follower_marks_its_restart(cfg, monkeypatch, capsys, fails):
    seen = []

    def execv(exe, argv):
        seen.append(os.environ.get(E.RESUME_ENV))
        if fails:
            raise OSError("no exec")

    monkeypatch.setattr(CM.os, "execv", execv)
    monkeypatch.setenv(E.RESUME_ENV, "")        # restored afterwards
    CM._reexec(cfg, "conductor", {"from_sha": "a" * 40, "to_sha": "b" * 40, "paths": [],
                                  "skills_changed": []}, True)
    assert seen == ["mailbox:conductor:0:0"]
    assert (E.RESUME_ENV in os.environ) is not fails
    assert ("code_changed" in capsys.readouterr().out) is fails


@pytest.mark.parametrize("text", [False, True])
def test_the_follow_command_exits_0_when_the_role_moves(cfg, session, monkeypatch, text):
    take(cfg, A)
    session(A)
    monkeypatch.setattr(CCD, "_herdr_supervisor", lambda cfg: None)
    monkeypatch.setattr(E, "_sleep_while_parent", lambda s, pid: take(cfg, B) and False)
    res = run("queue", "events", "--follow", "--for", "conductor", "--no-code-watch",
              *(["--text"] if text else []))
    assert res.exit_code == 0, res.output
    assert ("role_lost: " if text else '{"type": "role_lost"') in res.output
    assert E.reader_holder(cfg, "conductor") is None
    assert refused(run("queue", "events", "--follow", "--for", "conductor"))


def test_a_lost_role_leaves_the_held_digest_to_the_new_holder(cfg, session, monkeypatch):
    session(A)
    follow(cfg, quiet=True, hooks=[lambda: add_events(cfg, 1)])
    assert QT.Digest.load(cfg, "conductor").worth_printing
    real = E.read_since

    def read_then_take(conf, after=0, **kw):
        if kw.get("types") is None and "last" not in kw:       # the follower's own read
            take(cfg, B)
            return []
        return real(conf, after, **kw)

    monkeypatch.setattr(E, "read_since", read_then_take)
    later = dt.datetime.now().astimezone() + dt.timedelta(days=2)
    seen = follow(cfg, quiet=True, now=lambda: later, hooks=[lambda: None])
    assert [e["type"] for e in seen] == ["role_lost"]
    assert QT.Digest.load(cfg, "conductor").worth_printing


def test_role_lost_in_words():
    rec = {"term": 4, "session_id": B, "runner": "claude", "host": "h",
           "since": "2026-12-29T14:03:09+00:00"}
    line = CR.lost_line(rec, as_json=False)
    assert line.startswith("role_lost:") and "bbbbbbbb" in line
    assert "since 2026-12-29 14:03 (number 4)" in line


def test_the_conductors_mailbox_follower_ends_after_a_takeover(cfg, session):
    take(cfg, A)
    session(A)
    out, polls = io.StringIO(), []

    def stop():
        polls.append(1)
        if len(polls) == 1:
            take(cfg, B)
            M.send(cfg, to="conductor", frm="human", text="for B", kind="info")
        return len(polls) > 3

    M.follow(cfg, "conductor", out=out, stop=stop, poll_s=0.01, code_root=None)
    assert [e["type"] for e in printed(out)] == ["role_lost"]
    assert E.cursor_get(cfg, "mailbox:conductor") == 0
    with pytest.raises(CR.Refused):
        M.follow(cfg, "conductor", out=out, stop=lambda: True, code_root=None)


# ---- the runner -----------------------------------------------------------------------------

def test_a_runner_started_by_the_old_holder_is_not_refused(cfg, session, monkeypatch,
                                                           tmp_path):
    dirty = {**env_of(A), "NW_MAILBOX_ADDR": "conductor", "CURSOR_CONVERSATION_ID": "cur"}
    seen = []
    monkeypatch.setattr(RU, "foreground_refusal", lambda: None)
    monkeypatch.setattr(Q, "leftover_threads", lambda: False)
    monkeypatch.setattr(Q, "run", lambda cfg, **kw: seen.append(dict(os.environ)) or 0)
    monkeypatch.setattr(RJ, "run_job", lambda cfg, d: 0)
    monkeypatch.setattr(SW, "wake_unwatched", lambda cfg, addr, reason: (True, "ok"))

    CR.take(cfg, {"CURSOR_CONVERSATION_ID": "cur", "CLAUDECODE": "1"})
    session(A, NW_MAILBOX_ADDR="conductor", CURSOR_CONVERSATION_ID="cur")
    res = run("queue", "run", "--once")         # foreground
    assert res.exit_code == 0, res.output
    assert not set(CR.RUNNER_DROP) & set(seen[-1])
    take(cfg, B)

    def children():
        for args in (("queue", "runner-job", str(tmp_path / "job")),
                     ("mailbox", "wake", "--to", "conductor")):
            res = run(*args)
            assert res.exit_code == 0, res.output

    session(None)                               # what the cleaned runner starts
    children()
    session(A, NW_MAILBOX_ADDR="conductor")     # a runner still on the code from before
    children()
    assert refused(run("queue", "run", "--once"))
    assert refused(run("queue", "run", "--detach"))
    assert len(seen) == 1
    monkeypatch.setenv(L.HANDOVER_ENV, "9")     # its re-exec
    res = run("queue", "run")
    assert res.exit_code == 0, res.output
    assert not set(CR.RUNNER_DROP) & set(seen[-1])

    def popen(argv, **kw):
        seen.append(kw["env"])
        raise OSError("fake")

    with pytest.raises(ValueError, match="cannot start"):
        Q.detach_runner(cfg, ["nw", "queue", "run", "--detach"], tmp_path / "log",
                        popen=popen, env={**dirty, "HOME": "/h"})
    assert seen[-1]["HOME"] == "/h" and not set(CR.RUNNER_DROP) & set(seen[-1])

    restarted = RS.clean_env({**dirty, "HOME": "/h"})     # `queue restart`'s new runner
    assert restarted == {"HOME": "/h"}
    CR.check(cfg, restarted, "conductor")


# ---- what is shown and written down ---------------------------------------------------------

def test_brief_and_status_show_the_holder(cfg, session):
    session(A)
    assert BR.conductor_brief(cfg)["role"] is None
    assert "role: free" in BR.render_text(BR.conductor_brief(cfg))
    rec = take(cfg, A)[0]
    for payload in (BR.conductor_brief(cfg), CCD.conduct_status(cfg)):
        role = payload["role"]
        assert (role["session_id"], role["term"], role["since"]) == (A, 1, rec["since"])
        assert role["is_caller"] is True
    session(B)
    assert CCD.conduct_status(cfg)["role"]["is_caller"] is False
    since = rec["since"][:16].replace("T", " ")
    for command in ("conductor-brief", "conduct-status"):
        out = " ".join(run("queue", command).output.split())
        assert "role: session aaaaaaaa" in out and f"since {since} (number 1)" in out


def test_the_skill_says_how_to_take_and_lose_the_role():
    text = " ".join((ROOT / "skills" / "nw-conduct" / "SKILL.md").read_text().split())
    assert "runs `nw queue conductor-take` before arming the follower" in text
    assert "does **not** run it again on re-arm, compaction or `code_changed`" in text
    assert ("do not re-arm, do not take the role, report it to the human in one line, once, "
            "and stop conducting") in text
    assert "| `conductor_role_taken` | `conductor_role_taken` |" in text
