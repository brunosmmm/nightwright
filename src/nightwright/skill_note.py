"""SPEC-0830: note which skill text each agent session loaded, and say once when it has changed.

`nw-skill-note <claude|cursor|pi>` is the hook of all three agents, with the hook's JSON on stdin;
`changed()` is what an `nw` command calls. Only the standard library and `nightwright.paths` here
(never click, yaml, rich or the config): the hook runs on every file a Cursor session reads. The
hook always exits 0 and the check never fails a command."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

from . import paths

SESSION_VARS = ("PI_SESSION_ID", "CURSOR_CONVERSATION_ID", "CLAUDE_CODE_SESSION_ID")
MUTE_VAR = "NW_SKILL_NOTICE_MUTED"          # the session an outer `nw` process speaks for
KEEP_S = 30 * 24 * 3600                     # a record untouched this long is removed

_SAFE = re.compile(r"[A-Za-z0-9._-]+")      # a session id or a skill name
_SLASH = re.compile(r"/([A-Za-z0-9._-]+)(?=\s|$)")
_PI_SKILL = re.compile(r"/skill:([A-Za-z0-9._-]+)(?=\s|$)")
_CURSOR_ANSWERS = {"beforeReadFile": {"permission": "allow"},
                   "beforeSubmitPrompt": {"continue": True}}


def pi_agent_dir() -> Path:
    return Path(os.path.expanduser(os.environ.get("PI_CODING_AGENT_DIR") or "~/.pi/agent"))


def records_dir() -> Path:
    return Path(paths.data_dir()) / "agentic" / "skill_loads"


# --- finding the skill file ---------------------------------------------------------------

def _roots(agent: str, cwds: list) -> list[Path]:
    """The user skill roots, then the project roots of each working directory and its parents up
    to the repository root. Claude Code reads only the `.claude` ones."""
    home = Path.home()
    roots = [home / ".claude" / "skills"]
    kinds = [".claude"]
    if agent != "claude":
        roots += [home / ".agents" / "skills", home / ".cursor" / "skills",
                  pi_agent_dir() / "skills"]
        kinds += [".agents", ".cursor", ".pi"]
    for cwd in cwds:
        for folder in (Path(cwd), *Path(cwd).parents):
            roots += [folder / kind / "skills" for kind in kinds]
            if (folder / ".git").exists():
                break
    return roots


def _by_name(agent: str, name, cwds: list):
    """(name, path) of the skill called `name`, or None."""
    if not isinstance(name, str) or not _SAFE.fullmatch(name) or name in (".", ".."):
        return None
    for root in _roots(agent, cwds):
        path = root / name / "SKILL.md"
        if path.is_file():
            return name, str(path)
    return None


def _by_path(agent: str, read, cwds: list):
    """(name, path) of the skill whose file `read` is, links resolved, or None."""
    if not isinstance(read, str) or not read:
        return None
    if agent == "pi":
        read = read.removeprefix("@")       # Pi's read tool accepts `@path`
    read = os.path.expanduser(read)
    if not os.path.isabs(read):
        if not cwds:
            return None
        read = os.path.join(cwds[0], read)
    target = os.path.realpath(read)
    if not os.path.isfile(target):
        return None
    matches = []
    for root in _roots(agent, cwds):
        with contextlib.suppress(OSError):
            for folder in sorted(root.iterdir()):
                path = folder / "SKILL.md"
                # the folder name goes into the notice: the same names as `_by_name` takes
                if (_SAFE.fullmatch(folder.name) and path.is_file()
                        and os.path.realpath(path) == target):
                    matches.append((folder.name, str(path)))
    exact = [m for m in matches if m[1] == os.path.normpath(read)]
    return (exact or matches or [None])[0]


def _loaded(agent: str, payload: dict) -> list:
    """[(name, path)] of the skills this hook payload says were loaded."""
    cwds = [payload.get("cwd"), *(payload.get("workspace_roots") or [])]
    cwds = [c for c in cwds if isinstance(c, str) and os.path.isabs(c)]
    event, prompt = payload.get("hook_event_name"), payload.get("prompt")
    prompt = prompt if isinstance(prompt, str) else ""
    found = []
    if agent == "claude":
        if payload.get("agent_id"):         # a sub-agent's load is not the session's
            return []
        if event == "PreToolUse" and payload.get("tool_name") == "Skill":
            found.append(_by_name(agent, (payload.get("tool_input") or {}).get("skill"), cwds))
        elif event == "UserPromptSubmit" and (m := _SLASH.match(prompt)):
            found.append(_by_name(agent, m[1], cwds))
    elif agent == "cursor":
        if event == "beforeReadFile":
            found.append(_by_path(agent, payload.get("file_path"), cwds))
        elif event == "beforeSubmitPrompt":
            if m := _SLASH.match(prompt):
                found.append(_by_name(agent, m[1], cwds))
            for item in payload.get("attachments") or []:
                if isinstance(item, dict):
                    found.append(_by_path(agent, item.get("file_path"), cwds))
    elif agent == "pi":
        found.append(_by_path(agent, payload.get("path"), cwds))
        if m := _PI_SKILL.match(prompt):
            found.append(_by_name(agent, m[1], cwds))
    return [f for f in found if f]


# --- the record ---------------------------------------------------------------------------

def _digest(path: str):
    """The fingerprint of the file's text, None when it cannot be read."""
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


@contextlib.contextmanager
def _locked(folder: Path):
    """One reader-then-writer of the records at a time: an agent may load two skills at once."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _read(path: Path) -> dict:
    """{skill path: {"name", "sha256"}} of a record. Raises when it is absent or unreadable."""
    skills = json.loads(path.read_text(encoding="utf-8"))["skills"]
    return {k: v for k, v in skills.items()
            if isinstance(v, dict) and isinstance(v.get("name"), str)
            and isinstance(v.get("sha256"), str)}


def _write(path: Path, skills: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        tmp.write_text(json.dumps({"skills": skills}), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _prune(folder: Path) -> None:
    oldest = time.time() - KEEP_S
    for path in folder.iterdir():
        with contextlib.suppress(OSError):
            if path.stat().st_mtime < oldest:
                path.unlink()


def note(agent: str, payload: dict) -> None:
    """Record the skill files a hook payload says the session loaded."""
    session = payload.get("conversation_id" if agent == "cursor" else "session_id")
    if not isinstance(session, str) or not _SAFE.fullmatch(session):
        return
    found = _loaded(agent, payload)
    if not found:
        return
    folder = records_dir()
    folder.mkdir(parents=True, exist_ok=True)
    record = folder / f"{session}.json"
    with _locked(folder):
        try:
            skills = _read(record)
        except Exception:                   # absent, or unreadable: start again
            skills = {}
        for name, path in found:
            if digest := _digest(path):
                skills[path] = {"name": name, "sha256": digest}
        _write(record, skills)
        _prune(folder)


def _session(env) -> str:
    return next((env[k] for k in SESSION_VARS if env.get(k)), "")


@contextlib.contextmanager
def muted():
    """The `nw` processes started inside say nothing and mark nothing for this session: their
    stderr goes to a pipe, a log or nowhere. A session with another id is not affected."""
    session, before = _session(os.environ), os.environ.get(MUTE_VAR)
    if session:
        os.environ[MUTE_VAR] = session
    try:
        yield
    finally:
        if session:
            if before is None:
                os.environ.pop(MUTE_VAR, None)
            else:
                os.environ[MUTE_VAR] = before


def changed(env=None) -> None:
    """Print one line on stderr naming the skills whose file changed since this session loaded
    them, and remember the new text. Any error means no line."""
    try:
        env = os.environ if env is None else env
        session = _session(env)
        if not _SAFE.fullmatch(session) or env.get(MUTE_VAR) == session:
            return
        record = records_dir() / f"{session}.json"
        if not record.is_file():
            return
        with _locked(record.parent):
            skills = _read(record)
            stale = []
            for path, entry in skills.items():
                digest = _digest(path)
                if digest and digest != entry["sha256"]:
                    entry["sha256"] = digest
                    stale.append((entry["name"], path))
            os.utime(record)
            if not stale:
                return
            many = len(stale) > 1
            print(f"nw: the skill{'s' if many else ''} {', '.join(n for n, _ in stale)} changed "
                  f"since this session loaded {'them' if many else 'it'}; read "
                  f"{', '.join(p for _, p in stale)} again", file=sys.stderr)
            _write(record, skills)
    except Exception:
        return


def main() -> None:
    agent = sys.argv[1] if len(sys.argv) > 1 else ""
    event = None
    try:
        payload = json.loads(sys.stdin.read())
        event = payload.get("hook_event_name")
        note(agent, payload)
    except Exception:
        pass                                # a hook must never block the agent
    if agent == "cursor":                   # an unknown event gets both ways of saying "go on"
        answer = (_CURSOR_ANSWERS.get(event) if isinstance(event, str) else None)
        print(json.dumps(answer or {"permission": "allow", "continue": True}))


if __name__ == "__main__":
    main()
