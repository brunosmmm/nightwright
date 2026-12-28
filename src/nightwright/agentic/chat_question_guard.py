"""`nw-question-guard` (SPEC-0828): a `Stop` hook that blocks the end of a chat turn once when
the last message asks the human for a decision no open escalation record covers.

`--client cursor` (SPEC-0838) reads Cursor's `stop` payload instead and answers with a follow-up
message. Pi's extension (`chat_question_pi.js`) calls this with a payload in Claude Code's shape.

A light script on purpose, like `git_guard`: it runs at the end of every turn of every session,
so up to the project lookup it imports only the standard library and its equally light neighbors,
which need no more than `nightwright.paths` (never click, yaml, rich or the config). It fails open: it always exits
0, and any error or a 0.8 s timer ends it with no output."""
from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import sys
from pathlib import Path

from . import chat_question as CQ
from .git_guard import _is_conductor

TIMER_S = 0.8
TAIL_BYTES = 256 * 1024
MAX_SHOWN, MAX_CHARS = 3, 200
_SESSION = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,199}")     # it names a file


class _Timeout(BaseException):
    """Not an Exception: no handler on the way may swallow the timer."""


def _expire(signum, frame):
    raise _Timeout()


def _agent_run(env) -> bool:
    return bool(any(env.get(k) for k in ("NW_PERSONA", "NW_CAMPAIGN", "NW_RUN_ID"))
                or env.get("NW_PERSONA_RUN") == "1"
                or (env.get("CLAUDE_CODE_ENTRYPOINT") or "").startswith("sdk"))


def _transcript_text(path) -> str:
    """The text of the last assistant entry that is not a sidechain, from the file's tail."""
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        f.seek(max(0, size - TAIL_BYTES))
        lines = f.read().split(b"\n")
    for raw in reversed(lines[1:] if size > TAIL_BYTES else lines):
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if (not isinstance(rec, dict) or rec.get("type", rec.get("role")) != "assistant"
                or rec.get("isSidechain")):       # Cursor's lines carry `role`, not `type`
            continue
        content = (rec.get("message") or {}).get("content")
        if isinstance(content, list):
            content = "\n\n".join(str(b.get("text") or "") for b in content
                                  if isinstance(b, dict) and b.get("type") == "text")
        if isinstance(content, str) and content.strip():
            return content
    return ""


def _project(cwd):
    """`(cfg, name)` of the registered project `cwd` belongs to, else None. A linked worktree
    counts as its repository's main working tree."""
    if not cwd or not isinstance(cwd, str):
        return None
    r = subprocess.run(["git", "-C", cwd, "rev-parse", "--path-format=absolute",
                        "--show-toplevel", "--git-common-dir"], capture_output=True, text=True)
    if r.returncode:
        return None
    top, common = (Path(p) for p in r.stdout.splitlines()[:2])
    root = (common.parent if common.name == ".git" else top).resolve()

    from ..config import load_config
    from ..rules import registered_projects, resolve_research_context
    cfg = load_config()
    for name in registered_projects(cfg):
        theirs = resolve_research_context(cfg, name).get("root")
        if theirs and Path(theirs).resolve() == root:
            return cfg, name
    return None


def _open_records(cfg) -> list[dict]:
    """The open escalation records. Raises OSError for a store that cannot be read, so an
    unknown state blocks nothing."""
    d = Path(cfg["data_dir"]) / "agentic" / "escalations"
    if not d.exists():
        return []
    out = []
    for name in sorted(os.listdir(d)):
        if not (name.startswith("ESC-") and name.endswith(".json")):
            continue
        try:
            rec = json.loads((d / name).read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("status") == "open":
            out.append(rec)
    return out


def _reason(shown: list, addr: str) -> str:
    frm = shlex.quote(addr)
    quoted = "\n".join(
        f"- \"{q.quote if len(q.quote) <= MAX_CHARS else q.quote[:MAX_CHARS - 1] + '…'}\""
        for q in shown)
    return f"""nightwright: your last message asks for a decision that is not on the dashboard:
{quoted}
- File each question: `nw queue escalate --from {frm} --question "…" --yes`, adding `--idea` or `--spec` when it has one; for a parked campaign: `nw queue escalate <campaign> --defer --from {frm} --question "…" --yes`.
- When the command is refused because another question is open on that idea or spec and this one is a separate question, add `--another`. When the campaign already has a different open question, file this one without a campaign, `--idea` or `--spec`.
- If it is already filed, name its ESC-NNNN next to the question; if it is no decision, say so.
- When the human answers in chat, close it: `nw escalations answer <id> --text "…" --human-said "<the human's words>" --yes`. For a record without a campaign, after you have acted on the answer, record it: `nw escalations applied <id> --by {frm} --result "…" --yes`."""


def _claude_stop(payload: dict):
    """`(session, message, cwds)` of a payload in Claude Code's shape, else None."""
    if (payload.get("hook_event_name") != "Stop" or "cursor_version" in payload   # Cursor loading
            or payload.get("stop_hook_active")                                     # our hook
            or payload.get("agent_id") is not None):
        return None

    def message():
        text = payload.get("last_assistant_message")
        return text if isinstance(text, str) else _transcript_text(payload["transcript_path"])

    return payload.get("session_id"), message, [payload.get("cwd")]


def _cursor_stop(payload: dict):
    """The same for Cursor's `stop` payload (SPEC-0838): a completed turn that no hook's
    follow-up started."""
    if (payload.get("hook_event_name") != "stop" or payload.get("status") != "completed"
            or payload.get("loop_count") != 0):
        return None
    path, roots = payload.get("transcript_path"), payload.get("workspace_roots")
    if not isinstance(path, str) or not path or not isinstance(roots, list):
        return None
    return payload.get("conversation_id"), lambda: _transcript_text(path), roots


def check(text: str, env, client=None) -> str | None:
    """The block reason for the `Stop` payload `text`, or None. `client` is `cursor` for
    Cursor's `stop` payload."""
    payload = json.loads(text)
    if not isinstance(payload, dict):
        return None
    read = (_cursor_stop if client == "cursor" else _claude_stop)(payload)
    if not read:
        return None
    session, message, cwds = read
    if not isinstance(session, str) or not _SESSION.fullmatch(session):
        return None
    if _agent_run(env):
        return None
    addr = (env.get("NW_MAILBOX_ADDR") or "").strip()
    if addr == "conductor" or _is_conductor(session):
        return None
    requests = CQ.find_requests(message())
    if not requests:
        return None
    found = next((f for f in map(_project, cwds) if f), None)
    if not found:
        return None
    cfg, project = found
    left = CQ.uncovered(requests, _open_records(cfg), session)
    state = Path(cfg["data_dir"]) / "agentic" / "chat_questions" / f"{session}.json"
    told = set(json.loads(state.read_text(encoding="utf-8"))["told"]) if state.exists() else set()
    new = {}
    for q in left:
        if CQ.digest(q) not in told:
            new.setdefault(CQ.digest(q), q)
    if not new:
        return None
    shown = list(new)[:MAX_SHOWN]
    # remembered before it is said: a state that cannot be written says nothing
    state.parent.mkdir(parents=True, exist_ok=True)
    tmp = state.with_name(f".{state.name}.{os.getpid()}")
    tmp.write_text(json.dumps({"told": sorted(told | set(shown))}), encoding="utf-8")
    os.replace(tmp, state)
    return _reason([new[h] for h in shown], addr or f"steward:{project}")


def main(argv=None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    client = "cursor" if argv[:2] == ["--client", "cursor"] else None
    previous = None
    try:
        previous = signal.signal(signal.SIGALRM, _expire)
        signal.setitimer(signal.ITIMER_REAL, TIMER_S)
        reason = check(sys.stdin.read(), os.environ, client)
        signal.setitimer(signal.ITIMER_REAL, 0)
        if reason:
            out = ({"followup_message": reason} if client == "cursor"
                   else {"decision": "block", "reason": reason})
            sys.stdout.write(json.dumps(out) + "\n")
    except BaseException:           # fail open: never hold a session
        return
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        if previous is not None:
            signal.signal(signal.SIGALRM, previous)


if __name__ == "__main__":
    main()
