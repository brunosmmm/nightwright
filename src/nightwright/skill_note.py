"""SPEC-0830: note which skill text each agent session loaded, and say once when it has changed.

`nw-skill-note <claude|cursor|pi>` is the hook of all three agents, with the hook's JSON on stdin;
`changed()` is what an `nw` command calls. Only the standard library and `nightwright.paths` here
(never click, yaml, rich or the config): the hook runs on every file a Cursor session reads. The
hook always exits 0 and the check never fails a command.

SPEC-0839: a `plugin:skill` of an agent plugin is looked up where that plugin is installed, at the
load and again at the check, because an update puts the new text in another folder.

SPEC-0841: the Pi extension also sends the skills Pi says it loaded (name and file), which is how
a skill of a Pi package is found.

SPEC-0843: a Claude Code session also has plugins that are not listed as installed: those it was
started with, those under `.claude/skills/` and those synced from claude.ai.

SPEC-0853: a plugin it was started with as a zip file or a URL is looked up in the copy Claude Code
unpacked for the session."""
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
from urllib.parse import urlsplit

from . import paths

SESSION_VARS = ("PI_SESSION_ID", "CURSOR_CONVERSATION_ID", "CLAUDE_CODE_SESSION_ID")
MUTE_VAR = "NW_SKILL_NOTICE_MUTED"          # the session an outer `nw` process speaks for
KEEP_S = 30 * 24 * 3600                     # a record untouched this long is removed

_SAFE = re.compile(r"[A-Za-z0-9._-]+")      # a session id or a skill name
_TYPED = r"([A-Za-z0-9._-]+(?::[A-Za-z0-9._-]+)?)(?=\s|$)"      # `skill` or `plugin:skill`
_SLASH = re.compile("/" + _TYPED)
_PI_SKILL = re.compile("/skill:" + _TYPED)
_UNPACKED = re.compile(r"inline-([0-9]+)-([^.]+)")      # a `.` marks a staging folder
_FROM_URL = re.compile(r"url-[0-9]+-(.+)")
_SYNCED = "anthropic-skills"                # the plugin name of the skills synced from claude.ai
_CURSOR_MANIFESTS = (".cursor-plugin", ".claude-plugin")    # the first with a plugin.json counts
_CURSOR_ANSWERS = {"beforeReadFile": {"permission": "allow"},
                   "beforeSubmitPrompt": {"continue": True}}


def pi_agent_dir() -> Path:
    return Path(os.path.expanduser(os.environ.get("PI_CODING_AGENT_DIR") or "~/.pi/agent"))


def records_dir() -> Path:
    return Path(paths.data_dir()) / "agentic" / "skill_loads"


def _claude_dir() -> Path:
    return Path(os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"))


def _cursor_cache() -> Path:
    return Path.home() / ".cursor" / "plugins" / "cache"


def _safe(name) -> bool:
    return isinstance(name, str) and bool(_SAFE.fullmatch(name)) and name not in (".", "..")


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


# --- plugin and synced skills (SPEC-0839) -----------------------------------------------------
# A file that is not there, or that cannot be read or has another shape, counts as absent.

def _json(path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return doc if isinstance(doc, dict) else {}


def _folders(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.is_dir())
    except OSError:
        return []


def _newest(folders: list[Path], marker: str):
    """The folder whose file `marker` was modified last; one without it does not count."""
    found = []
    for folder in folders:
        with contextlib.suppress(OSError):
            found.append(((folder / marker).stat().st_mtime, folder))
    return max(found)[1] if found else None


def _below(path, folder):
    """The parts of `path` under `folder`, links resolved; None when it is not under it."""
    real, top = os.path.realpath(path), os.path.realpath(folder)
    return Path(real).relative_to(top).parts if Path(real).is_relative_to(top) else None


def _front_name(path: Path):
    """The safe `name:` of the file's front matter, else None."""
    with contextlib.suppress(OSError), open(path, encoding="utf-8", errors="replace") as fh:
        if fh.readline().strip() == "---":
            for line in fh:
                if line.strip() == "---":
                    break
                if line.startswith("name:"):
                    name = line[len("name:"):].strip().strip("\"'")
                    return name if _safe(name) else None
    return None


def _skills(root: str, manifests: tuple, listed=None) -> dict:
    """{skill name: SKILL.md path} of a plugin folder: its `skills/`, then what its plugin.json
    and `listed` (the `skills` of its marketplace entry) declare."""
    found: dict = {}

    def add(name, path: Path) -> None:
        if _safe(name) and path.is_file() and _below(path, root) is not None:
            found.setdefault(name, str(path))

    for folder in _folders(Path(root, "skills")):
        add(folder.name, folder / "SKILL.md")
    docs = (_json(Path(root, manifest, "plugin.json")) for manifest in manifests)
    for value in (next((d for d in docs if d), {}).get("skills"), listed):
        for declared in value if isinstance(value, list) else [value]:
            if not isinstance(declared, str):
                continue
            with contextlib.suppress(OSError, ValueError):      # no path at all: absent
                folder = Path(os.path.normpath(os.path.join(root, declared)))
                if _below(folder, root) is None:
                    continue
                if (folder / "SKILL.md").is_file():
                    add(_front_name(folder / "SKILL.md") or folder.name, folder / "SKILL.md")
                else:
                    for sub in _folders(folder):
                        add(sub.name, sub / "SKILL.md")
    return found


def _installed() -> dict:
    """{"<plugin>@<marketplace>": installs} of the installed Claude Code plugins."""
    plugins = _json(_claude_dir() / "plugins" / "installed_plugins.json").get("plugins")
    return plugins if isinstance(plugins, dict) else {}


def _installs(value) -> list[dict]:
    return [e for e in (value if isinstance(value, list) else [])
            if isinstance(e, dict) and isinstance(e.get("installPath"), str)
            and os.path.isabs(e["installPath"])
            and isinstance(e.get("projectPath") or "", str)]


def _install_for(installs: list, cwds: list):
    """The install a session in `cwds` uses: the nearest project's, else one without a project."""
    mine = [e for e in installs if e.get("projectPath")
            and any(_below(cwd, e["projectPath"]) is not None for cwd in cwds)]
    mine.sort(key=lambda e: len(e["projectPath"]), reverse=True)
    return (mine or [e for e in installs if not e.get("projectPath")] or [None])[0]


def _claude_skills(key: str, root: str) -> dict:
    plugin, _, market = key.partition("@")
    known = _json(_claude_dir() / "plugins" / "known_marketplaces.json").get(market)
    folder = known.get("installLocation") if isinstance(known, dict) else None
    entries = (_json(Path(folder, ".claude-plugin", "marketplace.json")).get("plugins")
               if isinstance(folder, str) else None)
    listed = next((e.get("skills") for e in (entries if isinstance(entries, list) else [])
                   if isinstance(e, dict) and e.get("name") == plugin), None)
    return _skills(root, (".claude-plugin",), listed)


def _plugin_skill(plugin: str, skill: str, path: str, source: str, ident: str, project=""):
    return (f"{plugin}:{skill}", path,
            {"source": source, "id": ident, "project": project or ""})


def _enabled(cwds: list) -> dict:
    """`enabledPlugins` of the settings files, the later file winning."""
    files = [_claude_dir() / "settings.json"]
    for cwd in cwds:
        files += [Path(cwd, ".claude", "settings.json"),
                  Path(cwd, ".claude", "settings.local.json")]
    merged: dict = {}
    for path in files:
        value = _json(path).get("enabledPlugins")
        merged.update(value if isinstance(value, dict) else {})
    return merged


def _in_claude(plugin: str, skill: str, cwds: list):
    enabled = _enabled(cwds)
    for key, value in sorted(_installed().items()):
        name, at, _ = key.partition("@")
        if name != plugin or not at or enabled.get(key) is False:
            continue
        install = _install_for(_installs(value), cwds)
        if install and (path := _claude_skills(key, install["installPath"]).get(skill)):
            return _plugin_skill(plugin, skill, path, "claude", key, install.get("projectPath"))
    return None


# --- plugins Claude Code does not list as installed (SPEC-0843) -------------------------------

def _manifest(folder: Path) -> Path:
    return folder / ".claude-plugin" / "plugin.json"


def _plugin_name(folder: Path) -> str:
    name = _json(_manifest(folder)).get("name")
    return name if _safe(name) else folder.name


def _claude_pid():
    pid = os.environ.get("CLAUDE_PID") or ""
    return pid if re.fullmatch("[0-9]+", pid) else None


def _cmdline(pid: str) -> list[str]:
    return os.fsdecode(Path(f"/proc/{pid}/cmdline").read_bytes()).split("\0")


def _options(args: list, option: str) -> list[str]:
    """The values of every `option` among the arguments, in both forms."""
    found = []
    for arg, after in zip(args, [*args[1:], ""]):
        if arg == option:
            found.append(after)
        elif arg.startswith(f"{option}="):
            found.append(arg.partition("=")[2])
    return found


def _plugin_dirs(args: list) -> list[str]:
    """The `--plugin-dir` values of a process with the arguments `args`, then the parts of
    `CLAUDE_CODE_PLUGIN_DIRS`."""
    variable = os.environ.get("CLAUDE_CODE_PLUGIN_DIRS") or ""
    return _options(args, "--plugin-dir") + variable.split(os.pathsep)


def _inline_folders(cwds: list) -> list[Path]:
    """The plugin folders the session was started with: the `--plugin-dir` arguments of the
    `claude` process, then `CLAUDE_CODE_PLUGIN_DIRS`."""
    args, base = [], cwds[0] if cwds else None
    if pid := _claude_pid():
        with contextlib.suppress(OSError):
            base = os.readlink(f"/proc/{pid}/cwd")
        with contextlib.suppress(OSError):
            args = _cmdline(pid)
    named = _plugin_dirs(args)
    folders = []
    for value in named:
        if not value or not (base or os.path.isabs(value)):
            continue
        folder = Path(os.path.normpath(os.path.join(base or "", value)))
        if os.path.isfile(_manifest(folder)) or os.path.isdir(folder / "skills"):
            folders.append(folder)
        else:                               # a folder of plugins
            folders += [p for p in _folders(folder) if os.path.isfile(_manifest(p))]
    return folders


def _skills_dir_folders(cwds: list) -> list[Path]:
    """The plugin folders among the user's and then the project's Claude Code skills."""
    roots = [_claude_dir() / "skills", *_roots("claude", cwds)[1:]]
    return [p for root in roots for p in _folders(root) if os.path.isfile(_manifest(p))]


def _in_folders(plugin: str, skill: str, folders: list):
    """(name, path, None) of the first of the plugin folders that has `skill`, or None."""
    for folder in folders:
        if path := _skills(str(folder), (".claude-plugin",)).get(skill):
            return f"{plugin}:{skill}", path, None
    return None


# --- plugin zips and URLs, which Claude Code unpacks (SPEC-0853) ------------------------------

def _slug(name: str) -> str:
    return re.sub("[^A-Za-z0-9]", "-", name)


def _stem(name: str) -> str:
    return name[:-4] if name.lower().endswith(".zip") else name


def _zipped(args: list) -> set:
    """{(kind, slug)} of the plugin zips and URLs of a process with the arguments `args`."""
    found = {("dir", _slug(_stem(os.path.basename(value))))
             for value in _plugin_dirs(args) if value.lower().endswith(".zip")}
    for url in _options(args, "--plugin-url"):
        with contextlib.suppress(ValueError):               # no URL at all
            found.add(("url", _slug(_stem(urlsplit(url).path.rpartition("/")[2]))))
    return found


def _start_time(pid: str) -> float:
    """When process `pid` started, on the clock of file modification times."""
    stat = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
    after_boot = int(stat[19]) / os.sysconf("SC_CLK_TCK")          # field 22, `starttime`
    return time.time() - (time.clock_gettime(time.CLOCK_BOOTTIME) - after_boot)


def _temp_folders(pid: str) -> list[str]:
    """Where process `pid` may have unpacked: its temporary folder, and the one named here."""
    text = os.fsdecode(Path(f"/proc/{pid}/environ").read_bytes())
    env = dict(item.partition("=")[::2] for item in text.split("\0"))
    folders = [env.get("CLAUDE_CODE_TMPDIR") or env.get("TMPDIR") or "/tmp",
               os.environ.get("CLAUDE_CODE_TMPDIR")]
    return list(dict.fromkeys(filter(None, folders)))


def _session_plugins(folder: Path, loaded: set, since: float):
    """(oldest time, [(n, name, folder)]) of the unpacked plugins of a session folder, or None
    when it cannot be the folder of a process that loaded `loaded` and started at `since`."""
    if folder.stat().st_uid != os.getuid():
        return None
    plugins, times = [], []
    for sub in _folders(folder):
        if not (m := _UNPACKED.fullmatch(sub.name)):
            continue
        url = _FROM_URL.fullmatch(m[2])
        if (("url", _slug(url[1])) if url else ("dir", _slug(m[2]))) not in loaded:
            return None
        times.append(sub.stat().st_mtime)
        plugins.append((int(m[1]), m[2], sub))
    if not times or min(times) < since:
        return None
    return min(times), sorted(plugins)


def _unpacked() -> list:
    """[(plugin name, folder)] of the plugins Claude Code unpacked for this session, in the order
    of their numbers."""
    if not (pid := _claude_pid()):
        return []
    try:
        if not (loaded := _zipped(_cmdline(pid))):
            return []
        since = _start_time(pid) - 0.1
        temps = _temp_folders(pid)
    except OSError:
        return []
    found = []
    for temp in temps:
        for folder in Path(temp).glob("claude-plugin-session-*"):
            with contextlib.suppress(OSError):
                if session := _session_plugins(folder, loaded, since):
                    found.append(session)
    plugins = []
    # a process unpacks right after it starts: a later one has later times
    for _, unnamed, folder in min(found)[1] if found else []:
        if not (_manifest(folder).is_file() or (folder / "skills").is_dir()):
            children = _folders(folder)                     # a zip of one wrapping folder
            folder = children[0] if len(children) == 1 else folder
        name = _json(_manifest(folder)).get("name")
        plugins.append((name if _safe(name) else unnamed, folder))
    return plugins


def _in_unpacked(plugin: str, skill: str, plugins: list):
    """(name, path, plugin) of `skill` in the first of the unpacked plugins that has it."""
    if found := _in_folders(plugin, skill, plugins):
        return _plugin_skill(plugin, skill, found[1], "unpacked", plugin)
    return None


def _synced_plugin_skill(plugin: str, skill: str):
    """The file of `skill` in the synced plugin `plugin`, or None. The bucket is the newest
    complete one; its plugins are found by their manifest, up to three levels down."""
    bucket = _newest(_folders(_claude_dir() / "plugins" / "synced"), ".last-complete-round")
    level, found = [bucket] if bucket else [], []
    for _ in range(3):
        below = []
        for folder in (p for parent in level for p in _folders(parent)):
            if folder.name.startswith(".") or folder.is_symlink():
                continue
            if not os.path.isfile(_manifest(folder)):
                below.append(folder)
            elif (_plugin_name(folder) == plugin
                    and (path := _skills(str(folder), (".claude-plugin",)).get(skill))):
                with contextlib.suppress(OSError):
                    found.append((_manifest(folder).stat().st_mtime, path))
        level = below
    return max(found)[1] if found else None


def _in_session(plugin: str, skill: str, cwds: list):
    """(name, path, plugin) of `plugin:skill` among all the plugins of a Claude Code session.
    Inline plugins of that name replace the others, also when they lack the skill."""
    enabled = _enabled(cwds)

    def on(kind: str) -> bool:
        return enabled.get(f"{plugin}@{kind}") is not False

    if on("inline"):
        named = [f for f in _inline_folders(cwds) if _plugin_name(f) == plugin]
        unpacked = [f for name, f in _unpacked() if name == plugin]
        if named or unpacked:
            return _in_folders(plugin, skill, named) or _in_unpacked(plugin, skill, unpacked)
    if found := _in_claude(plugin, skill, cwds):
        return found
    if on("skills-dir"):
        folders = [f for f in _skills_dir_folders(cwds) if _plugin_name(f) == plugin]
        if found := _in_folders(plugin, skill, folders):
            return found
    if on("synced") and (path := _synced_plugin_skill(plugin, skill)):
        return _plugin_skill(plugin, skill, path, "synced", plugin)
    return None


def _cursor_skills(market: str, plugin: str) -> dict:
    """The skills of the newest complete revision of a Cursor plugin."""
    revision = _newest(_folders(_cursor_cache() / market / plugin), ".cache-complete")
    return _skills(str(revision), _CURSOR_MANIFESTS) if revision else {}


def _in_cursor(skill: str, plugin=None) -> list:
    """The Cursor plugins (those called `plugin`, when given) that have `skill`."""
    matches = []
    for market in _folders(_cursor_cache()):
        for name in [plugin] if plugin else [p.name for p in _folders(market)]:
            if _safe(name) and (path := _cursor_skills(market.name, name).get(skill)):
                matches.append(_plugin_skill(name, skill, path, "cursor",
                                             f"{market.name}/{name}"))
    return matches


def _synced(skill: str):
    """The file of a synced skill, in the bucket whose manifest.json was modified last."""
    bucket = _newest(_folders(_claude_dir() / "skills" / "synced"), "manifest.json")
    path = bucket / skill / "SKILL.md" if bucket else None
    return str(path) if path and path.is_file() else None


def _in_caches(target: str, cwds: list):
    """The plugin or synced skill that holds the file `target` (links resolved), or None."""
    if os.path.basename(target) != "SKILL.md":
        return None
    synced = _claude_dir() / "skills" / "synced"
    parts = _below(target, synced)
    if parts and len(parts) == 3 and _safe(parts[1]):
        return f"{_SYNCED}:{parts[1]}", str(synced.joinpath(*parts)), None
    for source, cache in (("claude", _claude_dir() / "plugins" / "cache"),
                          ("cursor", _cursor_cache())):
        parts = _below(target, cache)
        if not parts or len(parts) < 4 or not (_safe(parts[0]) and _safe(parts[1])):
            continue
        market, plugin = parts[:2]
        root = str(cache.joinpath(*parts[:3]))
        key = f"{plugin}@{market}"
        skills = (_claude_skills(key, root) if source == "claude"
                  else _skills(root, _CURSOR_MANIFESTS))
        for skill, path in skills.items():
            if os.path.realpath(path) != target:
                continue
            if source == "cursor":
                return _plugin_skill(plugin, skill, path, source, f"{market}/{plugin}")
            installs = _installs(_installed().get(key))
            here = [e for e in installs
                    if os.path.realpath(e["installPath"]) == os.path.realpath(root)]
            install = _install_for(here, cwds) or _install_for(installs, cwds) or {}
            return _plugin_skill(plugin, skill, path, source, key, install.get("projectPath"))
    return None


def _current(entry: dict):
    """Where the file of a plugin skill's record entry is now, or None."""
    with contextlib.suppress(Exception):
        plugin, skill = entry["plugin"], entry["name"].partition(":")[2]
        if plugin["source"] == "claude":
            for install in _installs(_installed().get(plugin["id"])):
                if (install.get("projectPath") or "") == plugin["project"]:
                    if path := _claude_skills(plugin["id"], install["installPath"]).get(skill):
                        return path
        elif plugin["source"] == "cursor":
            market, _, name = plugin["id"].partition("/")
            return _cursor_skills(market, name).get(skill)
        elif plugin["source"] == "synced":
            return _synced_plugin_skill(plugin["id"], skill)
        elif plugin["source"] == "unpacked":
            mine = [f for name, f in _unpacked() if name == plugin["id"]]
            found = _in_unpacked(plugin["id"], skill, mine)
            return found and found[1]
    return None


# --- what a hook says was loaded ----------------------------------------------------------

def _by_name(agent: str, name, cwds: list):
    """(name, path, plugin) of the skill called `name` or `plugin:skill`, or None."""
    parts = name.split(":") if isinstance(name, str) else []
    if len(parts) not in (1, 2) or not all(map(_safe, parts)):
        return None
    if len(parts) == 1:
        for root in _roots(agent, cwds):
            path = root / name / "SKILL.md"
            if path.is_file():
                return name, str(path), None
        matches = _in_cursor(name) if agent == "cursor" else []
        return matches[0] if len(matches) == 1 else None
    plugin, skill = parts
    if plugin == _SYNCED and (path := _synced(skill)):
        return name, path, None
    if agent == "claude":
        return _in_session(plugin, skill, cwds)
    if matches := _in_cursor(skill, plugin):
        return matches[0]
    return _in_claude(plugin, skill, cwds)


def _listed(payload: dict) -> dict:
    """{name: file} of the skills Pi says it loaded (SPEC-0841); another shape counts as absent."""
    skills = payload.get("skills")
    if not isinstance(skills, dict):
        return {}
    return {name: path for name, path in skills.items()
            if _safe(name) and isinstance(path, str) and os.path.isabs(path)
            and os.path.isfile(path)}


def _by_path(agent: str, read, cwds: list, listed=None):
    """(name, path, plugin) of the skill whose file `read` is, links resolved, or None. A file
    that none of the lookups knows may be one of the `listed` skills."""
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
                    matches.append((folder.name, str(path), None))
    exact = [m for m in matches if m[1] == os.path.normpath(read)]
    if found := (exact or matches or [_in_caches(target, cwds)])[0]:
        return found
    return next(((name, path, None) for name, path in (listed or {}).items()
                 if os.path.realpath(path) == target), None)


def _loaded(agent: str, payload: dict) -> list:
    """[(name, path, plugin)] of the skills this hook payload says were loaded."""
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
        listed = _listed(payload)
        found.append(_by_path(agent, payload.get("path"), cwds, listed))
        if m := _PI_SKILL.match(prompt):
            # Pi expands the file it listed, whatever else has that name
            found.append(_by_path(agent, listed[m[1]], cwds, listed) if m[1] in listed
                         else _by_name(agent, m[1], cwds))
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
    """{skill path: {"name", "sha256", "plugin"?}} of a record. Raises when it is absent or
    unreadable."""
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


def _same_skill(entry: dict, name: str, plugin: dict) -> bool:
    other = entry.get("plugin")
    return (entry["name"] == name and isinstance(other, dict)
            and (other.get("source"), other.get("id")) == (plugin["source"], plugin["id"]))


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
        for name, path, plugin in found:
            if digest := _digest(path):
                entry = {"name": name, "sha256": digest}
                if plugin:                  # one entry per plugin skill, wherever its file was
                    skills = {k: v for k, v in skills.items()
                              if not _same_skill(v, name, plugin)}
                    entry["plugin"] = plugin
                skills[path] = entry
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
            stale, moved = [], False
            for path, entry in list(skills.items()):
                now = _current(entry) if "plugin" in entry else path
                digest = _digest(now) if now else None
                if not digest:
                    continue
                if now != path:             # a plugin update put the skill in another folder
                    skills.pop(path, None)
                    skills[now] = entry
                    moved = True
                if digest != entry["sha256"]:
                    entry["sha256"] = digest
                    stale.append((entry["name"], now))
            os.utime(record)
            if stale:
                many = len(stale) > 1
                print(f"nw: the skill{'s' if many else ''} {', '.join(n for n, _ in stale)} "
                      f"changed since this session loaded {'them' if many else 'it'}; read "
                      f"{', '.join(p for _, p in stale)} again", file=sys.stderr)
            if stale or moved:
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
