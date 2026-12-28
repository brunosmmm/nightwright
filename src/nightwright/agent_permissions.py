"""Claude Code permission rules for nightwright's own agent sessions (SPEC-0320).

The conductor and the stewards are long-lived Claude Code sessions that drive the queue with
`nw` commands. Under Claude Code's auto mode, a command the classifier sees as outward-facing
(e.g. `nw queue add` for a campaign that opens a GitHub PR) is refused unless an explicit allow
rule covers it, and Claude Code never lets an agent write its own permission settings. So the
rules are provisioned by the human-run install step: `nw skills install` merges ALLOW_RULES into
`permissions.allow` of the user settings file (~/.claude/settings.json), keeping every other key
and entry. User scope, because stewards run in other projects' repositories too.

The same install step sets up the SPEC-0828 question check for the two other chat clients
(SPEC-0838): a `stop` entry in Cursor's hooks.json and an extension file for Pi.

Tests MUST pass a tmp `path` — never read or write the real ~/.claude/settings.json, nor the
real Cursor or Pi files."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

_GROUPS = ("queue", "mailbox", "campaign", "escalations", "idea", "ideas", "spec", "hub", "next",
           "projects")
# The conductor and stewards address the mailbox with `NW_MAILBOX_ADDR=<addr> nw …`.
_ADDRESSED = ("queue", "mailbox", "campaign", "escalations", "idea", "spec")

ALLOW_RULES = tuple([f"Bash(nw {g} *)" for g in _GROUPS]
                    + [f"Bash(NW_MAILBOX_ADDR=* nw {g} *)" for g in _ADDRESSED])

# SPEC-0330: the exact rules the pre-rename `wt skills install` added. `nw skills install`
# removes these (and only these) so the settings file carries no dead `wt` grants.
LEGACY_RULES = tuple([f"Bash(wt {g} *)" for g in _GROUPS]
                     + [f"Bash(WT_MAILBOX_ADDR=* wt {g} *)" for g in _ADDRESSED])


# SPEC-0382: a PreToolUse hook that denies `AskUserQuestion` for a registered conductor session
# (covers a conductor started by hand, which `conductor-launch`'s --disallowedTools does not)
HOOK_EVENT = "PreToolUse"
HOOK_MATCHER = "AskUserQuestion"
# `|| true`: the guard denies through a JSON decision on stdout and exits 0; any other exit must not
# block, but click exits 2 (Claude Code's "block") for a usage error such as `No such command
# 'conductor-guard'` from an older `nw` on PATH, so the shell maps every failure to 0
HOOK_COMMAND = "nw queue conductor-guard || true"
HOOK_ENTRY = {"matcher": HOOK_MATCHER, "hooks": [{"type": "command", "command": HOOK_COMMAND}]}

# SPEC-0550: the cwd-aware git guard, a light console script (not the click CLI: it runs on every
# Bash call of every session). `|| true` for the same reason as above: only the hook's JSON
# decision may block, and a shell exit 127 (script not on PATH) must not.
GIT_GUARD_EXECUTABLE = "nw-conductor-git-guard"
GIT_GUARD_COMMAND = f"{GIT_GUARD_EXECUTABLE} || true"
GIT_GUARD_ENTRY = {"matcher": "Bash",
                   "hooks": [{"type": "command", "command": GIT_GUARD_COMMAND}]}

# SPEC-0828: the `Stop` hook that catches a question asked only in chat (no matcher: every turn
# end). `|| true` for the same reason as above.
STOP_EVENT = "Stop"
QUESTION_GUARD_EXECUTABLE = "nw-question-guard"
QUESTION_GUARD_COMMAND = f"{QUESTION_GUARD_EXECUTABLE} || true"
QUESTION_GUARD_ENTRY = {"hooks": [{"type": "command", "command": QUESTION_GUARD_COMMAND}]}


# SPEC-0830: note which skill text a session loaded (`nightwright.skill_note`)
SKILL_NOTE_COMMAND = "nw-skill-note claude || true"
SKILL_NOTE_ENTRIES = (                      # (event, entry)
    ("PreToolUse", {"matcher": "Skill",
                    "hooks": [{"type": "command", "command": SKILL_NOTE_COMMAND}]}),
    ("UserPromptSubmit", {"hooks": [{"type": "command", "command": SKILL_NOTE_COMMAND}]}),
)
CURSOR_COMMAND = "nw-skill-note cursor || true"
CURSOR_EVENTS = ("beforeReadFile", "beforeSubmitPrompt")
PI_MARKER = "// nightwright-managed: nw-skill-note"


# SPEC-0838: the same check for Cursor (a `stop` hook) and Pi (an extension that calls it)
CURSOR_HOOK_COMMAND = f"{QUESTION_GUARD_EXECUTABLE} --client cursor || true"
PI_EXTENSION_NAME = "nw-question-guard.js"
PI_EXTENSION_SOURCE = Path(__file__).parent / "agentic" / "chat_question_pi.js"


def default_settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def _load(path: Path) -> dict:
    """The settings document, {} when the file is absent. ValueError (never a rewrite) when it
    is not a JSON object or `permissions.allow` is not a list."""
    if not path.exists():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8") or "{}")
    except json.JSONDecodeError as e:
        raise ValueError(f"{path}: not valid JSON ({e}); fix it before installing permissions")
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: expected a JSON object")
    allow = (doc.get("permissions") or {}).get("allow", [])
    if not isinstance(doc.get("permissions", {}), dict) or not isinstance(allow, list):
        raise ValueError(f"{path}: permissions.allow must be a list")
    hooks = doc.get("hooks")
    hooks = {} if hooks is None else hooks      # `"hooks": null` is treated as {}
    for event in (HOOK_EVENT, STOP_EVENT, "UserPromptSubmit"):
        if not isinstance(hooks, dict) or not isinstance(hooks.get(event, []), list):
            raise ValueError(f"{path}: hooks.{event} must be a list")
    return doc


def _has_hook(doc, command=HOOK_COMMAND, event=HOOK_EVENT) -> bool:
    """True when some `event` entry already runs `command`."""
    for entry in (doc.get("hooks") or {}).get(event, []):
        for h in (entry.get("hooks") or []) if isinstance(entry, dict) else []:
            if isinstance(h, dict) and h.get("command") == command:
                return True
    return False


def hook_missing(path=None) -> bool:
    """True when the conductor-guard hook is not yet in the settings file."""
    return not _has_hook(_load(Path(path or default_settings_path())))


def git_guard_hook_missing(path=None) -> bool:
    """True when the SPEC-0550 git-guard hook is not yet in the settings file."""
    return not _has_hook(_load(Path(path or default_settings_path())), GIT_GUARD_COMMAND)


def question_guard_hook_missing(path=None) -> bool:
    """True when the SPEC-0828 `Stop` hook is not yet in the settings file."""
    return not _has_hook(_load(Path(path or default_settings_path())), QUESTION_GUARD_COMMAND,
                         STOP_EVENT)


def question_guard_executable(env=None):
    """Path of the `nw-question-guard` console script on `env`'s PATH, else None (see
    `git_guard_executable`)."""
    path = (os.environ if env is None else env).get("PATH")
    return shutil.which(QUESTION_GUARD_EXECUTABLE, path=path)


def _skill_note_wanted(doc) -> list:
    """The SKILL_NOTE_ENTRIES not yet in the settings document."""
    return [(event, entry) for event, entry in SKILL_NOTE_ENTRIES
            if not _has_hook(doc, SKILL_NOTE_COMMAND, event)]


def skill_note_hooks_missing(path=None) -> int:
    """How many of the SPEC-0830 entries are not yet in the settings file."""
    return len(_skill_note_wanted(_load(Path(path or default_settings_path()))))


def git_guard_executable(env=None):
    """Path of the `nw-conductor-git-guard` console script on `env`'s PATH (default: the
    process's), else None. The settings command ends in `|| true`, so a script that is not on
    the PATH Claude Code runs hooks with would never run and never complain."""
    path = (os.environ if env is None else env).get("PATH")
    return shutil.which(GIT_GUARD_EXECUTABLE, path=path)


def skill_note_executable(env=None):
    """Path of the `nw-skill-note` console script on `env`'s PATH, else None (SPEC-0830)."""
    path = (os.environ if env is None else env).get("PATH")
    return shutil.which("nw-skill-note", path=path)


def missing(path=None) -> list[str]:
    """ALLOW_RULES not yet present in the settings file, in ALLOW_RULES order."""
    path = Path(path or default_settings_path())
    present = set((_load(path).get("permissions") or {}).get("allow", []))
    return [r for r in ALLOW_RULES if r not in present]


def legacy_present(path=None) -> list[str]:
    """LEGACY_RULES (pre-rename `wt` grants) still present in the settings file."""
    path = Path(path or default_settings_path())
    present = set((_load(path).get("permissions") or {}).get("allow", []))
    return [r for r in LEGACY_RULES if r in present]


def install(path=None) -> list[str]:
    """`sync()`, returning only the added rules."""
    return sync(path)["added"]


def sync(path=None) -> dict:
    """Merge the missing ALLOW_RULES into `permissions.allow` and drop every LEGACY_RULES entry
    (SPEC-0330), and add the conductor-guard PreToolUse hook (SPEC-0382) and the question-guard
    Stop hook (SPEC-0828) unless present; returns
    {"added": [...], "removed": [...], "hook": bool (added now), "git_guard_hook": bool (the
    SPEC-0550 Bash git-guard entry, added now), "question_guard_hook": bool, "skill_note_hook":
    bool (a SPEC-0830 entry added now)}. When there is nothing to do the
    file is left untouched. Other keys and entries are kept as they are; the write is atomic."""
    path = Path(path or default_settings_path())
    doc = _load(path)
    added = missing(path)
    legacy = set(LEGACY_RULES)
    current = list((doc.get("permissions") or {}).get("allow", []))
    removed = [r for r in current if r in legacy]
    hook = not _has_hook(doc)
    git_guard = not _has_hook(doc, GIT_GUARD_COMMAND)
    question = not _has_hook(doc, QUESTION_GUARD_COMMAND, STOP_EVENT)
    skill_note = _skill_note_wanted(doc)
    if not (added or removed or hook or git_guard or question or skill_note):
        return {"added": [], "removed": [], "hook": False, "git_guard_hook": False,
                "question_guard_hook": False, "skill_note_hook": False}
    if added or removed:
        perms = doc.setdefault("permissions", {})
        perms["allow"] = [r for r in current if r not in legacy] + added
    entries = [(event, entry) for wanted, event, entry
               in ((hook, HOOK_EVENT, HOOK_ENTRY),
                   (git_guard, HOOK_EVENT, GIT_GUARD_ENTRY),
                   (question, STOP_EVENT, QUESTION_GUARD_ENTRY)) if wanted]
    for event, entry in entries + skill_note:
        if doc.get("hooks") is None:
            doc["hooks"] = {}
        doc["hooks"].setdefault(event, []).append(json.loads(json.dumps(entry)))
    _write_json(path, doc)
    return {"added": added, "removed": removed, "hook": hook, "git_guard_hook": git_guard,
            "question_guard_hook": question, "skill_note_hook": bool(skill_note)}


def _write_json(path: Path, doc: dict) -> None:
    """Atomic write that keeps the file's mode."""
    _write_atomic(path, json.dumps(doc, indent=2) + "\n")


def _write_atomic(path: Path, text: str) -> None:
    """Replace `path` with `text`, keeping the mode of an existing file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- Cursor and Pi: skill notes (SPEC-0830) -------------------------------------------------

def _load_cursor(path: Path) -> dict:
    """Cursor's hooks.json, {} when absent, for both installs (SPEC-0830, SPEC-0838). ValueError
    (never a rewrite) when it does not parse or has the wrong shape."""
    if not path.exists():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"{path}: not valid JSON ({e}); left as it is")
    if not isinstance(doc, dict) or doc.get("version", 1) != 1:
        raise ValueError(f"{path}: expected a JSON object with version 1; left as it is")
    hooks = doc.get("hooks", {})
    if not isinstance(hooks, dict) or any(not isinstance(hooks.get(e, []), list)
                                          for e in (*CURSOR_EVENTS, "stop")):
        raise ValueError(f"{path}: hooks.<event> must be a list; left as it is")
    return doc


def _cursor_wanted(doc: dict) -> list[str]:
    return [event for event in CURSOR_EVENTS
            if not any(isinstance(h, dict) and h.get("command") == CURSOR_COMMAND
                       for h in doc.get("hooks", {}).get(event, []))]


def cursor_hooks_missing(folder) -> int:
    return len(_cursor_wanted(_load_cursor(Path(folder) / "hooks.json")))


def cursor_sync(folder) -> bool:
    """Merge the two entries into `<folder>/hooks.json`, keeping every other; True when written."""
    path = Path(folder) / "hooks.json"
    doc = _load_cursor(path)
    wanted = _cursor_wanted(doc)
    if not wanted:
        return False
    doc.setdefault("version", 1)
    for event in wanted:
        doc.setdefault("hooks", {}).setdefault(event, []).append({"command": CURSOR_COMMAND})
    _write_json(Path(os.path.realpath(path)), doc)      # a linked file stays a link
    return True


def _pi_extension(folder) -> tuple[Path, str]:
    source = Path(__file__).with_name("skill_note_pi.ts").read_text(encoding="utf-8")
    return Path(folder) / "extensions" / "nw-skill-note.ts", source


def pi_extension_missing(folder) -> int:
    """1 when the extension is absent or not the packaged text, else 0."""
    path, source = _pi_extension(folder)
    return int(not path.is_file() or path.read_bytes() != source.encode())


def pi_sync(folder, force=False) -> bool:
    """Write the packaged extension; True when written. A file without our marker is somebody
    else's: ValueError unless `force`."""
    if not pi_extension_missing(folder):
        return False
    path, source = _pi_extension(folder)
    if path.exists() and not force and not path.read_bytes().startswith(PI_MARKER.encode()):
        raise ValueError(f"{path} exists and is not nightwright's (pass --force to overwrite)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return True


# --- Cursor and Pi: the question check (SPEC-0838) ------------------------------------------

def client_targets(dest=None, settings_path=None, cursor_hooks=None, pi_extensions=None):
    """`(Cursor hooks file, Pi extensions dir)` that `nw skills install` / `list` look at
    (SPEC-0838), None for one left alone. A path given as an option is taken as it is. Otherwise
    the client's own place, only when the client is there and neither `dest` nor `settings_path`
    points the install somewhere else."""
    hooks = Path(cursor_hooks) if cursor_hooks else None
    extensions = Path(pi_extensions) if pi_extensions else None
    if dest or settings_path:
        return hooks, extensions
    from . import skill_note
    cursor = Path.home() / ".cursor"
    if hooks is None and cursor.is_dir():
        hooks = cursor / "hooks.json"
    agent = skill_note.pi_agent_dir()
    if extensions is None and agent.is_dir():
        extensions = agent / "extensions"
    return hooks, extensions


def _has_cursor_hook(doc) -> bool:
    return any(isinstance(e, dict) and e.get("command") == CURSOR_HOOK_COMMAND
               for e in (doc.get("hooks") or {}).get("stop", []))


def cursor_hook_missing(path) -> bool:
    return not _has_cursor_hook(_load_cursor(Path(path)))


def install_cursor_hook(path) -> bool:
    """Add the question check to `hooks.stop` of Cursor's `path`, keeping every other entry.
    True when added now."""
    path = Path(path)
    doc = _load_cursor(path)
    if _has_cursor_hook(doc):
        return False
    doc.setdefault("version", 1)
    doc.setdefault("hooks", {}).setdefault("stop", []).append({"command": CURSOR_HOOK_COMMAND})
    _write_json(Path(os.path.realpath(path)), doc)      # a linked file stays a link
    return True


def question_extension_missing(directory) -> bool:
    """True when `directory` does not hold the shipped extension, as shipped."""
    target = Path(directory) / PI_EXTENSION_NAME
    return (not target.is_file()
            or target.read_bytes() != PI_EXTENSION_SOURCE.read_bytes())


def install_question_extension(directory) -> bool:
    """Put the shipped extension into Pi's `directory`. True when written now."""
    if not question_extension_missing(directory):
        return False
    _write_atomic(Path(directory) / PI_EXTENSION_NAME,
                  PI_EXTENSION_SOURCE.read_text(encoding="utf-8"))
    return True
