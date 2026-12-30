"""Pictures on review findings and decisions (SPEC-0993): the answer shape, its validation and
the permanent store `<data_dir>/attachments/<project>/` (files named by checksum, plus the
append-only `index.jsonl`). Nothing here ever removes from the store.

Agent output is untrusted: files are opened without following symlinks, and no problem with an
attachment raises out of `record` or `link`; it becomes a note."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import unicodedata
from pathlib import Path

RECORD_SCHEMA = "nw.attachment.record.v1"
FOLDER = ".nw-attach"
SETUP_NOTE_FILE = "attach-setup.txt"        # in the run folder: what `setup_folder` refused
ROLES = ("evidence", "before", "proposed")
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_PER_OWNER = 3
MAX_PER_RUN = 12
MAX_CAMPAIGN_BYTES = 20 * 1024 * 1024
CAPTION_MAX = 300
ABOUT_MAX = 20
ABOUT_LEN = 200
DECISIONS_MAX = 20
TITLE_MAX = 200
REASON_MAX = 2000
_NAME_MAX = 200
_NOTE_MAX = 4000
_SIGNATURES = ((b"\x89PNG\r\n\x1a\n", "image/png", ".png"), (b"\xff\xd8\xff", "image/jpeg", ".jpg"))
NOT_BROUGHT_BACK = "the pictures were not brought back from the worker"
NOTE_TITLE = "attachment refused"

# No key is required and `role` has no `enum`, so a CLI never rejects an answer over them.
_ATTACHMENTS = {"type": "array", "items": {"type": "object", "properties": {
    "path": {"type": "string"}, "caption": {"type": "string"}, "role": {"type": "string"}}}}
_ABOUT = {"type": "array", "items": {"type": "string"}}
FINDING_PROPERTIES = {"attachments": _ATTACHMENTS, "about": _ABOUT}
DECISIONS_PROPERTY = {"type": "array", "items": {"type": "object", "properties": {
    "title": {"type": "string"}, "reason": {"type": "string"},
    "attachments": _ATTACHMENTS, "about": _ABOUT}}}

PROMPT = f"""\
Pictures (optional): a finding may carry `attachments` (`path`, `caption`, `role` = `evidence`,
`before` or `proposed`) and `about` (strings naming what it concerns); an implementer may list
`decisions` (`title`, `reason`, `attachments`, `about`). Leave the keys out when you have nothing
to show. Only PNG and JPEG files inside the worktree are taken, without symlinks. Limits:
{MAX_FILE_BYTES // (1024 * 1024)} MiB a file, {MAX_PER_OWNER} files per finding or decision, \
{MAX_PER_RUN} per run, {MAX_CAMPAIGN_BYTES // (1024 * 1024)} MiB per campaign, {DECISIONS_MAX} \
decisions; `caption` {CAPTION_MAX}, `about` {ABOUT_MAX} strings of {ABOUT_LEN}, `title`
{TITLE_MAX} and `reason` {REASON_MAX} characters. New pictures go under `{FOLDER}/`, and only
when `{FOLDER}/.gitignore` is there (otherwise make none). Paths are relative to the worktree
root."""


def _declared(schema) -> tuple:
    """`(findings, decisions)`: which of the new keys `schema` declares."""
    props = (schema or {}).get("properties") or {}
    items = ((props.get("findings") or {}).get("items") or {}).get("properties") or {}
    return "attachments" in items, "decisions" in props


def takes_pictures(schema) -> bool:
    return any(_declared(schema))


# ---- the sanitizer ----------------------------------------------------------------------------

def clean_text(value: str, limit: int) -> str:
    """`value` without control characters (a line break or tab becomes a space) and lone
    surrogates, cut to `limit`."""
    out = "".join(" " if c in "\n\t" else c for c in value
                  if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs"))
    return out[:limit]


def _text(owner: dict, key: str, limit: int, where: str, notes: list) -> None:
    if key not in owner:
        return
    value = owner[key]
    if not isinstance(value, str):
        del owner[key]
        notes.append(f"{where}: `{key}` is not a string; dropped")
        return
    if len(clean_text(value, len(value))) > limit:
        notes.append(f"{where}: `{key}` cut to {limit} characters")
    owner[key] = clean_text(value, limit)


def _list(owner: dict, key: str, where: str, notes: list):
    if key not in owner:
        return None
    if not isinstance(owner[key], list):
        del owner[key]
        notes.append(f"{where}: `{key}` is not a list; dropped")
        return None
    return owner[key]


def _clean_extras(owner: dict, where: str, notes: list) -> dict:
    """A copy of `owner` with well-typed, limited `attachments` and `about`."""
    owner = dict(owner)
    files = _list(owner, "attachments", where, notes)
    if files is not None:
        kept = []
        for item in files:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                notes.append(f"{where}: an attachment without a string `path`; dropped")
                continue
            item = dict(item)
            _text(item, "caption", CAPTION_MAX, where, notes)
            if "role" in item and item["role"] not in ROLES:
                notes.append(f"{where}: unknown `role`; stored as `evidence`")
                item["role"] = "evidence"
            kept.append(item)
        owner["attachments"] = kept
    about = _list(owner, "about", where, notes)
    if about is not None:
        strings = [a for a in about if isinstance(a, str)]
        if len(strings) != len(about):
            notes.append(f"{where}: an `about` item is not a string; dropped")
        if len(strings) > ABOUT_MAX:
            notes.append(f"{where}: `about` cut to {ABOUT_MAX} strings")
        if any(len(a) > ABOUT_LEN for a in strings[:ABOUT_MAX]):
            notes.append(f"{where}: an `about` string cut to {ABOUT_LEN} characters")
        owner["about"] = [clean_text(a, ABOUT_LEN) for a in strings[:ABOUT_MAX]]
    return owner


def sanitize(answer, schema=None) -> tuple:
    """`(copy, notes)`: `answer` with every wrong-typed new key or item dropped and the text
    limits applied. `answer` is not changed. With a `schema`, only the keys it declares are
    touched; every other key is left for the conformance check."""
    if not isinstance(answer, dict):
        return answer, []
    findings, decisions = (True, True) if schema is None else _declared(schema)
    out, notes = dict(answer), []
    if findings and isinstance(out.get("findings"), list):
        out["findings"] = [_clean_extras(f, f"finding {i}", notes) if isinstance(f, dict) else f
                           for i, f in enumerate(out["findings"])]
    if decisions:
        items = _list(out, "decisions", "answer", notes)
        if items is not None:
            if len(items) > DECISIONS_MAX:
                notes.append(f"`decisions` cut to {DECISIONS_MAX}")
            kept = []
            for i, item in enumerate(items[:DECISIONS_MAX]):
                if not isinstance(item, dict):
                    notes.append(f"decision {i}: not an object; dropped")
                    continue
                item = _clean_extras(item, f"decision {i}", notes)
                _text(item, "title", TITLE_MAX, f"decision {i}", notes)
                _text(item, "reason", REASON_MAX, f"decision {i}", notes)
                kept.append(item)
            out["decisions"] = kept
    return out, notes


def stripped(answer):
    """A copy of `answer` without the new keys: what prompts built from stored answers see."""
    if not isinstance(answer, dict):
        return answer
    out = {k: v for k, v in answer.items() if k != "decisions"}
    if isinstance(out.get("findings"), list):
        out["findings"] = [{k: v for k, v in f.items() if k not in FINDING_PROPERTIES}
                           if isinstance(f, dict) else f for f in out["findings"]]
    return out


# ---- the folder agents write new pictures to --------------------------------------------------

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def setup_folder(worktree) -> str | None:
    """Make `<worktree>/.nw-attach/.gitignore` reading `*`, so the folder ignores itself. Nothing
    is written through a symlink. Returns why nothing was written, else None."""
    try:
        root = os.open(worktree, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                os.mkdir(FOLDER, dir_fd=root)
            except FileExistsError:
                pass
            try:
                folder = os.open(FOLDER, _DIR_FLAGS, dir_fd=root)
            except OSError:
                return f"`{FOLDER}` is not a real directory; nothing written"
            try:
                try:
                    fd = os.open(".gitignore", os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                 | os.O_NOFOLLOW, 0o644, dir_fd=folder)
                except FileExistsError:
                    if _ignores_all(folder):
                        return None
                    return (f"`{FOLDER}/.gitignore` exists and is not a file reading `*`; "
                            "nothing written")
                try:
                    os.write(fd, b"*\n")
                finally:
                    os.close(fd)
            finally:
                os.close(folder)
        finally:
            os.close(root)
    except OSError as e:
        return f"could not set up `{FOLDER}`: {e.strerror or e}"
    return None


def _ignores_all(folder: int) -> bool:
    try:
        fd = os.open(".gitignore", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError:
        return False
    try:
        return stat.S_ISREG(os.fstat(fd).st_mode) and os.read(fd, 16).strip() == b"*"
    finally:
        os.close(fd)


# ---- validation -------------------------------------------------------------------------------

class Refused(ValueError):
    """Why a named file is not taken."""


def read_picture(worktree, path: str) -> tuple:
    """`(bytes, mime type, extension)` of the picture at `path`, relative to `worktree`; raises
    `Refused`. No component may be a symlink."""
    if os.path.isabs(path):
        raise Refused("absolute path")
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise Refused("`..` in the path")
    if not parts:
        raise Refused("empty path")
    fds = []
    try:
        fds.append(os.open(worktree, os.O_RDONLY | os.O_DIRECTORY))
        for part in parts[:-1]:
            fds.append(os.open(part, _DIR_FLAGS, dir_fd=fds[-1]))
        fds.append(os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                           dir_fd=fds[-1]))
        if not stat.S_ISREG(os.fstat(fds[-1]).st_mode):
            raise Refused("not a regular file")
        data = b""
        while len(data) <= MAX_FILE_BYTES:
            chunk = os.read(fds[-1], MAX_FILE_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
    except Refused:
        raise
    except (OSError, ValueError) as e:
        raise Refused("cannot be opened without following a symlink: "
                      f"{getattr(e, 'strerror', None) or e}") from e
    finally:
        for fd in fds:
            os.close(fd)
    if len(data) > MAX_FILE_BYTES:
        raise Refused(f"over {MAX_FILE_BYTES // (1024 * 1024)} MiB")
    for magic, mime, ext in _SIGNATURES:
        if data.startswith(magic):
            return data, mime, ext
    raise Refused("not a PNG or JPEG file")


# ---- the store --------------------------------------------------------------------------------

def store_root(cfg) -> Path:
    return Path(cfg["data_dir"]) / "attachments"


def project_dir(cfg, project) -> Path:
    name = re.sub(r"[^A-Za-z0-9._-]", "_", str(project or ""))[:100]
    return store_root(cfg) / ("_none" if name in ("", ".", "..") else name)


def read_index(pdir: Path) -> list:
    """The index lines of one project (records and links); a torn line is skipped."""
    try:
        text = (pdir / "index.jsonl").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    out = []
    for line in text.split("\n"):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _append(pdir: Path, row: dict) -> None:
    path = pdir / "index.jsonl"
    data = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8", "replace")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":     # after a torn write
            data = b"\n" + data
        os.write(fd, data)
    finally:
        os.close(fd)


def _write_file(dest: Path, data: bytes) -> None:
    if dest.exists():
        return                              # equal files are stored once
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---- recording --------------------------------------------------------------------------------

def _owners(answer: dict) -> list:
    """`[(owner, index, item)]`: the findings with attachments or `about`, and every decision."""
    findings = answer.get("findings")
    out = [("finding", i, f) for i, f in enumerate(findings if isinstance(findings, list) else [])
           if isinstance(f, dict) and (f.get("attachments") or f.get("about"))]
    out += [("decision", i, d) for i, d in enumerate(answer.get("decisions") or [])]
    return out


def _setup_note(run_dir) -> list:
    try:
        return [(Path(run_dir) / SETUP_NOTE_FILE).read_text(encoding="utf-8")[:500]]
    except (OSError, ValueError):
        return []


def record(cfg, state: dict, persona: str, run_id: str, answer, *, worker=None, head=None,
           idea=None, run_dir=None) -> tuple:
    """Keep the pictures and decisions of one run's answer. Returns `(decisions, note)`: the
    `agent_decisions` event's list and the run's info note text (None without a problem). For a
    run on a `worker` no named path is read. Never raises."""
    notes, decisions = _setup_note(run_dir) if run_dir else [], []
    try:
        clean, found = sanitize(answer)
        notes += found
        owners = _owners(clean) if isinstance(clean, dict) else []
        for owner, _i, item in owners:
            if owner == "decision":             # listed even when the store cannot be written
                decisions.append({"title": item.get("title") or "",
                                  "reason": item.get("reason") or "",
                                  "about": item.get("about") or [], "files": []})
        if owners:
            _store(cfg, state, persona, run_id, owners, decisions, notes, worker=worker,
                   head=head, idea=idea)
    except Exception as e:                      # noqa: BLE001 — a bad attachment never fails a run
        notes.append(f"attachments not recorded: {type(e).__name__}: {e}")
    note = clean_text("; ".join(notes), _NOTE_MAX) if notes else None
    return decisions, note


def _store(cfg, state, persona, run_id, owners, decisions, notes, *, worker, head, idea) -> None:
    from . import store
    from .followups import finding_key
    cid = state["id"]
    pdir = project_dir(cfg, state.get("project"))
    pdir.mkdir(parents=True, exist_ok=True)
    worktree = (state.get("repo") or {}).get("worktree")
    with store.attachments_lock(pdir):
        rows = read_index(pdir)
        done = {(r.get("run_id"), r.get("owner"), r.get("index")): r for r in rows
                if r.get("campaign") == cid and r.get("owner")}
        campaign_files = {f["sha256"]: f["bytes"] for r in rows if r.get("campaign") == cid
                          for f in r.get("files") or []}
        in_run = decision_n = 0
        left_behind = False
        for owner, index, item in owners:
            files = []
            for att in item.get("attachments") or []:
                if worker:
                    left_behind = True
                    continue
                shown = clean_text(att["path"], _NAME_MAX)
                try:
                    if len(files) >= MAX_PER_OWNER:
                        raise Refused(f"over {MAX_PER_OWNER} files per {owner}")
                    if in_run >= MAX_PER_RUN:
                        raise Refused(f"over {MAX_PER_RUN} files per run")
                    if not worktree:
                        raise Refused("the campaign has no worktree")
                    data, mime, ext = read_picture(worktree, att["path"])
                    sha = hashlib.sha256(data).hexdigest()
                    if sha not in campaign_files and \
                            sum(campaign_files.values()) + len(data) > MAX_CAMPAIGN_BYTES:
                        raise Refused(f"over {MAX_CAMPAIGN_BYTES // (1024 * 1024)} MiB "
                                      "per campaign")
                    _write_file(pdir / (sha + ext), data)
                except Refused as e:
                    notes.append(f"{shown}: {e}")
                    continue
                except OSError as e:
                    notes.append(f"{shown}: could not be stored: {e.strerror or e}")
                    continue
                campaign_files[sha] = len(data)
                in_run += 1
                files.append({"sha256": sha, "type": mime, "bytes": len(data),
                              "caption": att.get("caption") or "",
                              "role": att.get("role") or "evidence",
                              "name": clean_text(os.path.basename(att["path"]), _NAME_MAX)})
            old = done.get((run_id, owner, index))
            if old is not None:                 # an adopted runner records the run again
                files = old.get("files") or []
            if owner == "decision":
                decisions[decision_n]["files"] = [
                    {k: f[k] for k in ("sha256", "caption", "role")} for f in files]
                decision_n += 1
            if old is not None:
                continue
            title = clean_text(str(item.get("title") or ""), TITLE_MAX)
            extra = {"key": finding_key(state.get("spec_id"), str(item.get("title") or ""),
                                        item["files"] if isinstance(item.get("files"), list)
                                        else []),
                     "severity": clean_text(str(item.get("severity") or ""), 20)} \
                if owner == "finding" else {"reason": item.get("reason") or ""}
            _append(pdir, {"schema": RECORD_SCHEMA, "ts": store.now_iso(),
                           "project": state.get("project"), "campaign": cid, "idea": idea,
                           "spec": state.get("spec_id"), "run_id": run_id, "persona": persona,
                           "head": head, "owner": owner, "index": index, "title": title,
                           "about": item.get("about") or [], "files": files, **extra})
        if left_behind:
            notes.append(NOT_BROUGHT_BACK)


def link(cfg, state: dict, *, run_id=None, commit=None, merged=None) -> None:
    """Append `{campaign, run_id, commit}` or `{campaign, merged}` to the index, when the index
    holds records of that run or campaign and not this line yet. Never raises."""
    row = {"campaign": state.get("id"), "run_id": run_id, "commit": commit} if commit \
        else {"campaign": state.get("id"), "merged": merged}
    if not (commit or merged):
        return
    try:
        from . import store
        pdir = project_dir(cfg, state.get("project"))
        if not (pdir / "index.jsonl").is_file():
            return
        with store.attachments_lock(pdir):
            rows = read_index(pdir)
            mine = [r for r in rows if r.get("campaign") == row["campaign"] and r.get("owner")
                    and (not commit or r.get("run_id") == run_id)]
            if mine and not any(all(r.get(k) == v for k, v in row.items()) for r in rows):
                _append(pdir, {"schema": RECORD_SCHEMA, "ts": store.now_iso(), **row})
    except Exception:                           # noqa: BLE001 — a link line never fails a step
        pass
