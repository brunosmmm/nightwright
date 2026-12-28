"""SPEC-0859: every git call the runner makes to a remote.

A background call (the default) runs git with no terminal or askpass prompt and, unless
`agentic.background_git.use_key_store` is true, without the SSH agent and credential helpers, so
nothing can pop up on the human's desktop. A refused sign-in is kept in
`<agentic>/signin/<key>.<access>.json` and no further background call is made to that remote
until the configuration or the remote changes, or the human acts (a `foreground` call, or a
resume they run: `human_resumed`). `evidence` tells from git's own files that the human fetched
since a refusal; it starts no subprocess."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shlex
from pathlib import Path
from urllib.parse import urlsplit

from . import gitops as git
from . import project as P
from . import store

_REFUSED = re.compile(
    r"Permission denied \(|agent refused operation|sign_and_send_pubkey"
    r"|Host key verification failed|Authentication failed|could not read Username"
    r"|could not read Password|terminal prompts disabled|returned error: 40[13]"
    r"|Repository not found|Permission to .+ denied")
_NO_WRITE = re.compile(r"returned error: 403|Permission to .+ denied")
_NO_PROMPT = {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": "",
              "SSH_ASKPASS_REQUIRE": "never", "GCM_INTERACTIVE": "never",
              "GIT_SSH_VARIANT": "ssh"}
_NO_KEY_STORE = ("-o", "IdentityAgent=none", "-o", "ControlMaster=no",
                 "-o", "PubkeyAcceptedAlgorithms=-sk-*,webauthn-*")
# one shell word, quotes and escapes kept
_WORD = re.compile(r"""(?:\\.|'[^']*'|"(?:\\.|[^"\\])*"|[^\s'"\\])+""")
_SCP = re.compile(r"^(?:([^/@:\[]+)@)?(\[[^\]]+\]|[^/:\[]+):")


class SignInBlocked(git.GitError):
    """The background sign-in to the remote was refused, now or before."""


def use_key_store(cfg) -> bool:
    sec = (cfg.get("agentic") or {}).get("background_git")
    return isinstance(sec, dict) and sec.get("use_key_store") is True


def host_name(host) -> str:
    return "GitHub" if host == "github.com" else host or "the remote"


# ---- git's files (no subprocess) ---------------------------------------------------------

def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _git_dirs(root) -> tuple[Path, Path]:
    """(git dir, common git dir) of the checkout or worktree at `root`."""
    gitdir = Path(root) / ".git"
    if gitdir.is_file():
        gitdir = Path(root) / _text(gitdir).removeprefix("gitdir:").strip()
    return gitdir, gitdir / _text(gitdir / "commondir").strip()


def repo_root(path) -> str:
    """The main checkout of the repository `path` is a checkout or worktree of."""
    common = Path(os.path.realpath(_git_dirs(path)[1]))
    return str(common.parent) if common.name == ".git" else os.path.realpath(path)


def evidence_paths(root, remote, base) -> tuple[Path, Path, Path, Path]:
    """(FETCH_HEAD, reflog, loose ref, packed-refs) of `<remote>/<base>`."""
    gitdir, common = _git_dirs(root)
    ref = f"refs/remotes/{remote}/{base}"
    return gitdir / "FETCH_HEAD", common / "logs" / ref, common / ref, common / "packed-refs"


def evidence(root, remote, base, since: float) -> float | None:
    """When the branch was last fetched after `since`, or None: a new reflog entry of the
    tracking ref, or a `FETCH_HEAD` that names `base` at that ref's tip."""
    head, log, loose, packed = evidence_paths(root, remote, base)
    times = []
    lines = _text(log).splitlines()
    try:
        # the file time is exact; the entry's own time shows `git gc` only rewrote the log
        at = log.stat().st_mtime
        if at >= since and int(lines[-1].split("\t")[0].rsplit(" ", 2)[-2]) >= int(since):
            times.append(at)
    except (OSError, ValueError, IndexError):
        pass
    ref = f"refs/remotes/{remote}/{base}"
    tip = _text(loose).strip() or next(
        (ln.split()[0] for ln in _text(packed).splitlines() if ln.split()[1:] == [ref]), "")
    try:
        at = head.stat().st_mtime
    except OSError:
        at = None
    if tip and at is not None and at >= since and any(
            ln.startswith(tip + "\t") and f"branch '{base}' of " in ln
            for ln in _text(head).splitlines()):
        times.append(at)
    return max(times, default=None)


# ---- refusal records -----------------------------------------------------------------------

def records_dir(cfg) -> Path:
    return store.agentic_dir(cfg) / "signin"


def _path(cfg, top: str, remote: str, access: str) -> Path:
    key = hashlib.sha1(f"{top}\0{remote}".encode()).hexdigest()[:16]
    return records_dir(cfg) / f"{key}.{access}.json"


def _load(path: Path) -> dict | None:
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def record(cfg, root, remote, access: str = "read") -> dict | None:
    return _load(_path(cfg, repo_root(root), remote, access))


def fingerprint(cfg, root, remote) -> str:
    """What a new attempt could turn out differently for; all read locally."""
    top = repo_root(root)
    out = git.git(top, "config", "--get-regexp",
                  r"^(remote\.|url\.|credential\.|core\.sshcommand)", check=False).stdout
    mine = (f"remote.{remote}.url ", f"remote.{remote}.pushurl ")
    lines = [ln for ln in out.splitlines() if not ln.startswith("remote.") or ln.startswith(mine)]
    try:
        st = os.stat(os.path.expanduser("~/.ssh/config"))
        ssh = [st.st_size, st.st_mtime_ns]
    except OSError:
        ssh = None
    parts = [lines, _text(P.config_path(top)), ssh,
             (cfg.get("agentic") or {}).get("background_git")]
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


def _error(cfg, op, remote, host, detail) -> SignInBlocked:
    fix = ("check the key agent or credential helper, then run `nw queue sentinel run`"
           if use_key_store(cfg) else "use a key that works without an agent, or set "
           "agentic.background_git.use_key_store: true")
    return SignInBlocked(["git", op, remote], 1,
                         f"could not sign in to {host_name(host)} in the background: {detail}\n"
                         f"To fix it, {fix}.")


def _refuse(cfg, op, top, remote, host, detail, access="read") -> SignInBlocked:
    """Keep the refusal (journalled once, when the record is created) and return the error."""
    path = _path(cfg, top, remote, access)
    rec = {"root": top, "remote": remote, "host": host,
           "at": dt.datetime.now().astimezone().isoformat(), "detail": detail,
           "config": fingerprint(cfg, top, remote)}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
    tmp.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    created = True
    try:
        os.link(tmp, path)
    except FileExistsError:
        created = _load(path) is None
        os.replace(tmp, path)
    tmp.unlink(missing_ok=True)
    if created:
        from .queue import journal
        journal(cfg, "git_signin_failed", repo=top, remote=remote, host=host, access=access,
                detail=detail)
    return _error(cfg, op, remote, host, detail)


def _blocked(cfg, op, top, remote, push: bool) -> None:
    """Raise when a record forbids the call; drop one whose configuration has changed."""
    current = None
    for access in ("read", "write") if push else ("read",):
        rec = _load(_path(cfg, top, remote, access))
        if rec is None:
            continue
        current = current or fingerprint(cfg, top, remote)
        if rec.get("config") == current:
            raise _error(cfg, op, remote, rec.get("host"), rec.get("detail"))
        _path(cfg, top, remote, access).unlink(missing_ok=True)


def forget(cfg, root) -> None:
    """Drop every record of the repository."""
    top = repo_root(root)
    for path in records_dir(cfg).glob("*.json"):
        if (_load(path) or {}).get("root") == top:
            path.unlink(missing_ok=True)


def human_resumed(cfg, campaign) -> None:
    """The human resumed `campaign`: one new background attempt for its repository. Never
    raises (the resume is already written)."""
    try:
        root = (store.read_state(cfg, campaign).get("repo") or {}).get("root")
        if root:
            forget(cfg, root)
    except (OSError, ValueError):
        pass


# ---- the calls -----------------------------------------------------------------------------

def _ssh_command(path, options) -> tuple[str, str]:
    """(program name, command) of the SSH command git would use, `options` inserted right after
    the program: `ssh` takes the first value of an option."""
    raw = os.environ.get("GIT_SSH_COMMAND") \
        or git.git(path, "config", "--get", "core.sshCommand", check=False).stdout.strip() \
        or (shlex.quote(os.environ["GIT_SSH"]) if os.environ.get("GIT_SSH") else "ssh")
    for word in _WORD.finditer(raw):
        if re.match(r"[A-Za-z_]\w*=", word.group()):
            continue
        name = os.path.basename((shlex.split(word.group()) or [""])[0])
        added = " ".join(shlex.quote(o) for o in options)
        return name, f"{raw[:word.end()]} {added}{raw[word.end():]}"
    return "", raw


def _parse(url: str) -> tuple[str | None, str | None, int | None]:
    """(host, SSH destination, port) of a remote URL; no host for a local one and no
    destination for one that does not use SSH."""
    if "://" in url:
        try:
            u = urlsplit(url)
            host, port = u.hostname, u.port
        except ValueError:
            return None, None, None
        if u.scheme == "file":
            return None, None, None
        if u.scheme not in ("ssh", "git+ssh", "ssh+git") or not host:
            return host, None, None
        return host, f"{u.username}@{host}" if u.username else host, port
    m = _SCP.match(url)
    if not m:
        return None, None, None
    user, host = m.group(1), m.group(2).strip("[]")
    return host, f"{user}@{host}" if user else host, None


def _urls(path, remote, push: bool) -> list[str]:
    r = git.git(path, "remote", "get-url", "--all", *(["--push"] if push else []), remote,
                check=False)
    return r.stdout.splitlines() if r.returncode == 0 else [remote]


def _not_tried(path, name, command, env, dest, port) -> str | None:
    """Why silence cannot be ensured for an SSH remote, else None."""
    if name != "ssh":
        return f"not tried: the SSH program {name or command!r} is not `ssh`"
    args = ["-G", *(["-p", str(port)] if port else []), "--", dest]
    r = git._run(["sh", "-c", f'{command} "$@"', "sh", *args], cwd=path, env=env, timeout=30)
    for line in r.stdout.splitlines():
        key, _, value = line.partition(" ")
        if key.lower() in ("proxyjump", "proxycommand") and value.strip().lower() != "none":
            return f"not tried: SSH reaches {dest} through a ProxyJump or ProxyCommand"
    return None


def _call(cfg, path, remote, args, *, foreground: bool, timeout_s):
    op = args[0]
    top = repo_root(path)
    if foreground:
        r = git.git(path, *args, timeout=timeout_s)
        for access in ("read", "write"):
            _path(cfg, top, remote, access).unlink(missing_ok=True)
        return r
    push = op == "push"
    _blocked(cfg, op, top, remote, push)
    keys = use_key_store(cfg)
    options = ["-o", "BatchMode=yes", *([] if keys else _NO_KEY_STORE)]
    name, command = _ssh_command(path, options)
    env = {**_NO_PROMPT, "GIT_SSH_COMMAND": command,
           **({} if keys else {"SSH_AUTH_SOCK": ""})}
    remotes = [_parse(u) for u in _urls(path, remote, push)]
    host = next((h for h, _, _ in remotes if h), None)
    if not keys:
        for h, dest, port in remotes:
            why = dest and _not_tried(path, name, command, env, dest, port)
            if why:
                raise _refuse(cfg, op, top, remote, h, why)
    try:
        return git.git(path, *([] if keys else ["-c", "credential.helper="]), *args, env=env,
                       timeout=timeout_s)
    except git.GitError as e:
        line = next((ln.strip() for ln in e.tail.splitlines() if _REFUSED.search(ln)), None)
        if line is None and keys and host and e.code == -1 and e.tail.startswith("timed out"):
            line = e.tail                       # it can be an unanswered prompt
        if line is None:
            raise
        access = "write" if push and _NO_WRITE.search(line) else "read"
        raise _refuse(cfg, op, top, remote, host, line[:500], access) from e


def fetch(cfg, root, remote, ref, *, foreground=False, quiet=False,
          timeout_s=git._NETWORK_TIMEOUT) -> None:
    _call(cfg, root, remote, ["fetch", *(["-q"] if quiet else []), remote, ref],
          foreground=foreground, timeout_s=timeout_s)


def push_branch(cfg, worktree, remote, branch, set_upstream=True, *, foreground=False) -> None:
    _call(cfg, worktree, remote, ["push", *(["-u"] if set_upstream else []), remote, branch],
          foreground=foreground, timeout_s=git._NETWORK_TIMEOUT)


def remote_tip(cfg, repo, remote, branch, *, foreground=False,
               timeout_s=git._NETWORK_TIMEOUT) -> str | None:
    """The commit of `branch` on `remote`, None when the remote has no such branch."""
    ref = f"refs/heads/{branch}"
    out = _call(cfg, repo, remote, ["ls-remote", remote, ref], foreground=foreground,
                timeout_s=timeout_s).stdout
    return next((ln.split()[0] for ln in out.splitlines() if ln.split()[1:] == [ref]), None)


def push_leased(cfg, worktree, remote, branch, expect, *, foreground=False,
                timeout_s=git._NETWORK_TIMEOUT) -> str:
    """Push HEAD as `branch` of `remote` and return it. A missing branch is created; an existing
    one is overwritten only while its tip is `expect` (`--force-with-lease`, SPEC-0852). Raises
    `GitError` for any other tip."""
    ref = f"refs/heads/{branch}"
    if not foreground:                  # a blocked push does not read the remote first
        _blocked(cfg, "push", repo_root(worktree), remote, True)
    tip = remote_tip(cfg, worktree, remote, branch, foreground=foreground, timeout_s=timeout_s)
    if tip is not None and tip != expect:
        raise git.GitError(["git", "push", remote, branch], 1,
                           f"the branch {branch} has a commit the queue did not push")
    head = git.rev_parse(worktree)
    _call(cfg, worktree, remote,
          ["push", f"--force-with-lease={ref}:{tip or ''}", remote, f"HEAD:{ref}"],
          foreground=foreground, timeout_s=timeout_s)
    return head
