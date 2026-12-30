"""Pictures on review findings and decisions (SPEC-0993): the answer shape, its validation and
the permanent store `<data_dir>/attachments/<project>/` (files named by checksum, plus the
append-only `index.jsonl`), with its only readers (SPEC-0994). Nothing here ever removes from the
store, and reading it creates nothing.

A run on a worker (SPEC-0995): `pack` reads the named files in the job tree, `hold` writes the sent
bytes to the run folder, and `record` checks them again there. Only those held bytes are removed.

A person or agent may also attach files to a question or an idea (SPEC-1002, `--attach`): those
records have the owner `attached`, and a refused file there fails the command.

A gate writes pictures into the folder `NW_GATE_PICTURES` names (SPEC-1003):
`gates/pictures/<log stem>/`. `read_gate_pictures` takes them, on a worker and on this machine, and
`record_gate` keeps a campaign's with the owner `gate`. These are the only files removed from
outside the store besides a worker's held bytes.

Agent output is untrusted: files are opened without following symlinks, and no problem with an
attachment raises out of `record` or `link`; it becomes a note."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import unicodedata
from pathlib import Path

from ..spec_links import link_value
from ..specmeta import split_frontmatter

RECORD_SCHEMA = "nw.attachment.record.v2"
FOLDER = ".nw-attach"
SETUP_NOTE_FILE = "attach-setup.txt"        # in the run folder: what `setup_folder` refused
ROLES = ("evidence", "before", "proposed")
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_PER_OWNER = 3
MAX_PER_RUN = 12
MAX_CAMPAIGN_BYTES = 20 * 1024 * 1024
CAPTION_MAX = 300
META_KEYS_MAX = 20                                      # per finding or decision (SPEC-0994)
META_VALUES_MAX = 128                                   # per key
META_KEY_LEN = 64
META_VALUE_LEN = 200
DECISIONS_MAX = 20
TITLE_MAX = 200
REASON_MAX = 2000
_NAME_MAX = 200
_NOTE_MAX = 4000
_SIGNATURES = ((b"\x89PNG\r\n\x1a\n", "image/png", ".png"), (b"\xff\xd8\xff", "image/jpeg", ".jpg"))
HELD_FILE = "worker-attachments.json"      # in the run folder of a collected worker run
HELD_DIR = "worker-attachments"            # and its bytes, named by their checksum
NOT_BROUGHT_BACK = "the pictures were not brought back from the worker"
OLD_WORKER = f"{NOT_BROUGHT_BACK} because it runs an older version"
NOT_HELD = "the pictures sent by the worker could not be held"
MAX_SENT_BYTES = MAX_CAMPAIGN_BYTES        # of distinct files, one run's `done` frame
GATE_PICTURES_ENV = "NW_GATE_PICTURES"      # SPEC-1003: the folder a gate writes pictures to
GATE_PICTURES = "pictures"                  # under `gates/`
MAX_PER_GATE = 12                           # distinct files of one gate in one run
MAX_GATE_BYTES = 20 * 1024 * 1024           # of a campaign's gate pictures, apart from agents'
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_B64_MAX = (MAX_FILE_BYTES + 2) // 3 * 4
_NOTES_MAX = 100
_REF_CAPTION, _REF_SHOWN = 60, 3              # a picture named where a finding is passed on
NOTE_TITLE = "attachment refused"

# No key is required and `role` has no `enum`, so a CLI never rejects an answer over them.
_ATTACHMENTS = {"type": "array", "items": {"type": "object", "properties": {
    "path": {"type": "string"}, "caption": {"type": "string"}, "role": {"type": "string"}}}}
_METADATA = {"type": "object",
             "additionalProperties": {"type": "array", "items": {"type": "string"}}}
FINDING_PROPERTIES = {"attachments": _ATTACHMENTS, "metadata": _METADATA}
_UNPROMPTED = (*FINDING_PROPERTIES, "about")     # `about`: what answers carried before SPEC-0994
DECISIONS_PROPERTY = {"type": "array", "items": {"type": "object", "properties": {
    "title": {"type": "string"}, "reason": {"type": "string"},
    "attachments": _ATTACHMENTS, "metadata": _METADATA}}}

PROMPT = f"""\
Pictures (optional): a finding may carry `attachments` (`path`, `caption`, `role` = `evidence`,
`before` or `proposed`) and `metadata` (flat key-value data on what it concerns: each key holds a
list of plain strings, as in `{{"net": ["VBUS"]}}`); an implementer or spec writer may list \
`decisions` (`title`,
`reason`, `attachments`, `metadata`). Leave the keys out when you have nothing to show. Only PNG
and JPEG files inside the worktree are taken, without symlinks. Limits:
{MAX_FILE_BYTES // (1024 * 1024)} MiB a file, {MAX_PER_OWNER} files per finding or decision, \
{MAX_PER_RUN} per run, {MAX_CAMPAIGN_BYTES // (1024 * 1024)} MiB per campaign, {DECISIONS_MAX} \
decisions; `caption` {CAPTION_MAX}, `title` {TITLE_MAX} and `reason` {REASON_MAX} characters;
`metadata` {META_KEYS_MAX} keys of {META_KEY_LEN} characters, {META_VALUES_MAX} values of \
{META_VALUE_LEN} characters per key, and what is over these is dropped. New pictures go under
`{FOLDER}/`, and only when `{FOLDER}/.gitignore` is there (otherwise make none). Paths are
relative to the worktree root."""

LAYOUT_PROMPT = """\
Planned layout: before a layout changes (something on a page, screen, drawing or board moves, is
resized, removed or rearranged, or an area is added), list a decision with a picture of the planned
layout (`role` `proposed`) and, if you can make it, one of the layout as it is (`before`); an
implementer makes them before editing the layout. Use the tools at hand, leave it out if you cannot
draw it, and do not wait for approval."""


def _declared(schema) -> tuple:
    """`(findings, decisions)`: which of the new keys `schema` declares."""
    props = (schema or {}).get("properties") or {}
    items = ((props.get("findings") or {}).get("items") or {}).get("properties") or {}
    return "attachments" in items, "decisions" in props


def takes_pictures(schema) -> bool:
    return any(_declared(schema))


def prompt_for(schema) -> str:
    """The pictures paragraph of a persona with this `schema`; "" when it takes none. Who may
    list `decisions` is also asked for a picture of a planned layout (SPEC-1003)."""
    findings, decisions = _declared(schema)
    if not (findings or decisions):
        return ""
    return PROMPT + ("\n" + LAYOUT_PROMPT if decisions else "")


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


def _metadata(owner: dict, where: str, notes: list) -> None:
    """Make `metadata`, and the `about` list of an older answer, one well-typed, limited
    `metadata`. What is wrong or over a limit is dropped, never cut."""
    pairs, given = [], False
    if "metadata" in owner:
        meta = owner.pop("metadata")
        if isinstance(meta, dict):
            pairs, given = list(meta.items()), True
        else:
            notes.append(f"{where}: `metadata` is not an object; dropped")
    about = _list(owner, "about", where, notes)
    if about is not None:
        del owner["about"]
        pairs.append(("about", about))
        given = True
    if not given:
        return
    why, merged, out = {}, {}, {}           # `why`: each problem once, in the order found
    for key, values in pairs:
        if not isinstance(values, list):
            why["a `metadata` value that is not a list"] = True
            continue
        strings = [v for v in values if isinstance(v, str)]
        if len(strings) != len(values):
            why["a `metadata` value that is not a string"] = True
        kept = merged.setdefault(clean_text(key, len(key)), {})     # equal keys are merged
        kept.update(dict.fromkeys(clean_text(v, len(v)) for v in strings))
    for key, values in merged.items():
        values = [v for v in values if v]
        if not key or not values:
            continue
        if len(key) > META_KEY_LEN:
            why[f"a `metadata` key over {META_KEY_LEN} characters"] = True
            continue
        short = [v for v in values if len(v) <= META_VALUE_LEN]
        if len(short) != len(values):
            why[f"a `metadata` value over {META_VALUE_LEN} characters"] = True
        if not short:
            continue
        if len(out) >= META_KEYS_MAX:
            why[f"`metadata` over {META_KEYS_MAX} keys"] = True
            continue
        if len(short) > META_VALUES_MAX:
            why[f"over {META_VALUES_MAX} values under one `metadata` key"] = True
        out[key] = short[:META_VALUES_MAX]
    notes += [f"{where}: {problem}; dropped" for problem in why]
    owner["metadata"] = out


def _clean_extras(owner: dict, where: str, notes: list) -> dict:
    """A copy of `owner` with well-typed, limited `attachments` and `metadata`."""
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
    _metadata(owner, where, notes)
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
        out["findings"] = [{k: v for k, v in f.items() if k not in _UNPROMPTED}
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
        data = _read_capped(fds[-1])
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
    kind = _signature(data)
    if kind is None:
        raise Refused("not a PNG or JPEG file")
    return (data, *kind)


def _read_capped(fd: int) -> bytes:
    """The file's bytes, at most one over `MAX_FILE_BYTES`."""
    data = b""
    while len(data) <= MAX_FILE_BYTES:
        chunk = os.read(fd, MAX_FILE_BYTES + 1 - len(data))
        if not chunk:
            break
        data += chunk
    return data


def read_named(path) -> tuple:
    """`(bytes, mime type, extension, file name)` of the picture at the caller's own `path`
    (SPEC-1002); raises `Refused` with the path and the reason. The file itself may not be a
    symlink; parent folders may."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except (OSError, ValueError) as e:
        why = "is a symlink" if os.path.islink(path) else \
            f"cannot be opened: {getattr(e, 'strerror', None) or e}"
        raise Refused(f"{path}: {why}") from e
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused(f"{path}: not a regular file")
        data = _read_capped(fd)
    except OSError as e:
        raise Refused(f"{path}: cannot be read: {e.strerror or e}") from e
    finally:
        os.close(fd)
    if len(data) > MAX_FILE_BYTES:
        raise Refused(f"{path}: over {MAX_FILE_BYTES // (1024 * 1024)} MiB")
    kind = _signature(data)
    if kind is None:
        raise Refused(f"{path}: not a PNG or JPEG file")
    return (data, *kind, clean_text(os.path.basename(path), _NAME_MAX))


def read_all(paths) -> list:
    """SPEC-1002: `read_named` of each path of one command, one entry per checksum; at most
    `MAX_PER_OWNER` paths."""
    paths = list(paths or ())
    if len(paths) > MAX_PER_OWNER:
        raise Refused(f"{paths[MAX_PER_OWNER]}: over {MAX_PER_OWNER} files per command")
    out = {}
    for path in paths:
        data, mime, ext, name = read_named(path)
        sha = hashlib.sha256(data).hexdigest()
        out.setdefault(sha, {"source_path": str(path), "sha256": sha, "data": data,
                             "type": mime, "ext": ext, "name": name})
    return list(out.values())


def _signature(data: bytes):
    """`(mime type, extension)` by the first bytes, or None."""
    return next(((mime, ext) for magic, mime, ext in _SIGNATURES if data.startswith(magic)), None)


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


# ---- reading the store (SPEC-0994): no folder, file or lock is created -------------------------


def _project_dirs(cfg) -> list:
    try:
        return sorted(p for p in store_root(cfg).iterdir() if p.is_dir())
    except (FileNotFoundError, NotADirectoryError):
        return []


def _with_metadata(rec: dict) -> dict:
    """A copy of a stored record with `metadata`; an older one's `about` list is its `about`."""
    rec = dict(rec)
    about = rec.pop("about", None)
    if not isinstance(rec.get("metadata"), dict):
        rec["metadata"] = {"about": about} if about else {}
    return rec


def listing(cfg, *, project=None, commit=None, idea=None, spec=None, campaign=None, run_id=None,
            metadata=()) -> list:
    """Every project's records that pass all the filters, oldest first, each with its `commits`,
    `merged` SHAs and file `path`s. `commit` is a SHA prefix; `metadata` is `(key, value)` pairs."""
    exts = {mime: ext for _magic, mime, ext in _SIGNATURES}
    out = []
    for pdir in _project_dirs(cfg):
        rows = read_index(pdir)
        links = [r for r in rows if not r.get("owner")]
        for rec in rows:
            if not rec.get("owner"):
                continue
            rec = _with_metadata(rec)
            mine = [r for r in links if r.get("campaign") == rec.get("campaign")]
            rec["commits"] = [r["commit"] for r in mine
                              if r.get("commit") and r.get("run_id") == rec.get("run_id")]
            rec["merged"] = [r["merged"] for r in mine if r.get("merged")]
            rec["files"] = [{**f, "path": str((pdir / (f["sha256"] + exts[f["type"]])).absolute())}
                            for f in rec.get("files") or []]
            if any(want is not None and rec.get(key) != want for key, want in
                   (("project", project), ("campaign", campaign), ("run_id", run_id))):
                continue
            if any(want is not None and str(rec.get(key) or "").lower() != want.lower()
                   for key, want in (("idea", idea), ("spec", spec))):
                continue
            if commit is not None and not any(
                    str(sha or "").lower().startswith(commit.lower())
                    for sha in (rec.get("head"), *rec["commits"], *rec["merged"])):
                continue
            if all(value in rec["metadata"].get(key, ()) for key, value in metadata):
                out.append(rec)
    return sorted(out, key=lambda r: str(r.get("ts") or ""))


def records(cfg) -> list:
    """Every project's records, oldest first, each with `metadata` (SPEC-1000)."""
    out = [_with_metadata(rec) for pdir in _project_dirs(cfg) for rec in read_index(pdir)
           if rec.get("owner")]
    return sorted(out, key=lambda r: str(r.get("ts") or ""))


def grouped(recs) -> dict | None:
    """The `{"findings": [...], "decisions": [...]}` of records given oldest first, or None without
    an entry. Findings are joined by `key`, decisions by title and reason. With `attached` records
    (SPEC-1002) or `gate` records (SPEC-1003) there is also an `attached` list, one entry per
    `source`."""
    findings, decisions, attached = {}, {}, {}
    for rec in recs:
        if rec["owner"] == "finding":
            entry = findings.setdefault(rec.get("key"), {"key": rec.get("key"), "title": "",
                                                         "severity": "", "metadata": {},
                                                         "files": []})
            entry.update(title=rec.get("title") or "", severity=rec.get("severity") or "")
        elif rec["owner"] in ("attached", "gate"):      # SPEC-1003: a gate's are listed there too
            entry = attached.setdefault(rec.get("source"), {"source": rec.get("source"),
                                                            "title": "", "metadata": {},
                                                            "files": []})
            entry["title"] = rec.get("title") or ""
        else:
            entry = decisions.setdefault(
                (rec.get("title"), rec.get("reason")),
                {"title": rec.get("title") or "", "reason": rec.get("reason") or "",
                 "metadata": {}, "files": []})
        for key, values in rec["metadata"].items():
            have = entry["metadata"].setdefault(key, [])
            for value in values:
                if value not in have:
                    have.append(value)
        for f in rec.get("files") or []:
            if all(f["sha256"] != x["sha256"] for x in entry["files"]):
                entry["files"].append({k: f.get(k) for k in ("sha256", "caption", "role")})
    out = {"findings": [f for f in findings.values() if f["files"] or f["metadata"]],
           "decisions": list(decisions.values())}
    if attached:
        out["attached"] = list(attached.values())
    return out if out["findings"] or out["decisions"] or attached else None


def for_campaign(cfg, state: dict) -> dict | None:
    """One campaign's `grouped` records; the index is oldest first."""
    return grouped(_with_metadata(rec)
                   for rec in read_index(project_dir(cfg, state.get("project")))
                   if rec.get("owner") and rec.get("campaign") == state.get("id"))


def finding_pictures(cfg, state: dict) -> dict:
    """`{key: [{sha256, role, caption, path}]}`: the stored pictures of this campaign's findings,
    one per checksum under a key, in index order; a repeat takes the later role and caption
    (SPEC-1001). Only reads and never raises: what cannot be read is left out."""
    exts = {mime: ext for _magic, mime, ext in _SIGNATURES}
    found: dict = {}
    try:
        pdir = project_dir(cfg, state.get("project"))
        for rec in read_index(pdir):
            if rec.get("owner") != "finding" or rec.get("campaign") != state.get("id"):
                continue
            try:
                for f in rec.get("files") or []:
                    sha, ext = f.get("sha256"), exts.get(f.get("type"))
                    if not ext or not isinstance(sha, str) or not _SHA.fullmatch(sha):
                        continue
                    found.setdefault(rec["key"], {})[sha] = {
                        "sha256": sha, "role": str(f.get("role") or "evidence"),
                        "caption": " ".join(str(f.get("caption") or "").split()),
                        "path": str((pdir / (sha + ext)).absolute())}
            except Exception:                   # noqa: BLE001 — a malformed record is left out
                continue
    except Exception:                           # noqa: BLE001 — naming a picture never fails a step
        pass
    return {key: list(files.values()) for key, files in found.items()}


def story_pictures(cfg, state: dict) -> dict:
    """What the campaign story shows of this campaign's stored pictures (SPEC-1004): `paths`,
    `{sha256: path}` of every stored file of its records, and `findings`,
    `{(run_id, title): [{sha256, role, caption, path}]}` of its finding records, one per
    checksum, with `path` None for a file that is gone. Only reads and never raises: what cannot
    be read is left out."""
    exts = {mime: ext for _magic, mime, ext in _SIGNATURES}
    paths: dict = {}
    findings: dict = {}
    try:
        pdir = project_dir(cfg, state.get("project"))
        for rec in read_index(pdir):
            if not rec.get("owner") or rec.get("campaign") != state.get("id"):
                continue
            try:
                for f in rec.get("files") or []:
                    sha, ext = f.get("sha256"), exts.get(f.get("type"))
                    if not ext or not isinstance(sha, str) or not _SHA.fullmatch(sha):
                        continue
                    stored = pdir / (sha + ext)
                    path = str(stored.absolute()) if stored.is_file() else None
                    if path:
                        paths[sha] = path
                    if rec["owner"] == "finding":
                        key = (str(rec.get("run_id")), str(rec.get("title") or ""))
                        findings.setdefault(key, {})[sha] = {
                            "sha256": sha, "role": str(f.get("role") or "evidence"),
                            "caption": str(f.get("caption") or ""), "path": path}
            except Exception:                   # noqa: BLE001 — a malformed record is left out
                continue
    except Exception:                           # noqa: BLE001 — showing the story matters more
        pass
    return {"paths": paths,
            "findings": {key: list(files.values()) for key, files in findings.items()}}


def idea_pictures(cfg, idea_id) -> list:
    """`[{name, path}]`: the `attached` pictures of one idea, from idea commands and from
    questions about it, one per checksum (SPEC-1002). Never raises: a store that cannot be read
    gives none."""
    from ..ideas_queue import idea_key
    try:
        want, found = idea_key(idea_id), {}
        if want:
            for rec in listing(cfg):
                if rec.get("owner") == "attached" and idea_key(rec.get("idea")) == want:
                    for f in rec["files"]:
                        found.setdefault(f["sha256"], {"name": f.get("name") or "",
                                                       "path": f["path"]})
        return list(found.values())
    except Exception:                       # noqa: BLE001 — showing the idea matters more
        return []


def short_refs(files: list) -> str:
    """`before 1a2b3c4d5e6f "Caption"; evidence 0f9e8d7c6b5a`: the last 3 pictures, then
    `+N more` (SPEC-1001)."""
    out = []
    for f in files[-_REF_SHOWN:]:
        caption = f["caption"][:_REF_CAPTION].rstrip()
        out.append(f"{f['role']} {f['sha256'][:12]}" + (f' "{caption}"' if caption else ""))
    if len(files) > _REF_SHOWN:
        out.append(f"+{len(files) - _REF_SHOWN} more")
    return "; ".join(out)


def brief_lines(files: list) -> list:
    """The lines under a finding of a fix brief: each of its last 3 pictures with the stored
    file, then `+N more` (SPEC-1001)."""
    out = []
    for f in files[-_REF_SHOWN:]:
        caption = f' "{f["caption"]}"' if f["caption"] else ""
        out.append(f"  picture ({f['role']}){caption}: {f['path']}")
    if len(files) > _REF_SHOWN:
        out.append(f"  +{len(files) - _REF_SHOWN} more")
    return out


def read_picture_by_sha(cfg, sha256):
    """`(bytes, content type)` of the stored picture with this checksum, or None. Only a regular
    file, no symlink, within the size limit, a PNG or JPEG whose content has that checksum."""
    if not isinstance(sha256, str) or not _SHA.fullmatch(sha256):
        return None
    for pdir in _project_dirs(cfg):
        for _magic, _mime, ext in _SIGNATURES:
            try:
                fd = os.open(pdir / (sha256 + ext), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except OSError:
                continue
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    continue
                data = _read_capped(fd)
            except OSError:
                continue
            finally:
                os.close(fd)
            kind = _signature(data)
            if kind and len(data) <= MAX_FILE_BYTES and hashlib.sha256(data).hexdigest() == sha256:
                return data, kind[0]
    return None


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


# ---- attached by a person or an agent (SPEC-1002) ---------------------------------------------

def stored_path(cfg, project, picture: dict) -> str:
    """Where `put_files` keeps a picture of `read_all`."""
    return str((project_dir(cfg, project) / (picture["sha256"] + picture["ext"])).absolute())


def put_files(cfg, project, files) -> list:
    """Write the pictures of `read_all` to the project's store; `[{name, path}]`. Raises
    OSError."""
    pdir = project_dir(cfg, project)
    pdir.mkdir(parents=True, exist_ok=True)
    for f in files:
        _write_file(pdir / (f["sha256"] + f["ext"]), f["data"])
    return [{"name": f["name"], "path": stored_path(cfg, project, f)} for f in files]


def store_attached(cfg, *, project, files, source, title, campaign=None, idea=None,
                   spec=None) -> list:
    """Keep the pictures of `read_all` with an `attached` index record of the question or idea
    `source`; a file already recorded for it is left out of the record. Returns `[{name, path}]`
    of every file. Raises OSError."""
    from . import store
    stored = put_files(cfg, project, files)
    pdir = project_dir(cfg, project)
    with store.attachments_lock(pdir):
        have = {f.get("sha256") for r in read_index(pdir)
                if r.get("owner") == "attached" and r.get("source") == source
                for f in r.get("files") or []}
        new = [{"sha256": f["sha256"], "type": f["type"], "bytes": len(f["data"]),
                "caption": f["name"], "role": "evidence", "name": f["name"]}
               for f in files if f["sha256"] not in have]
        if new:
            _append(pdir, {"schema": RECORD_SCHEMA, "ts": store.now_iso(), "project": project,
                           "campaign": campaign, "idea": idea, "spec": spec, "run_id": None,
                           "persona": None, "head": None, "owner": "attached", "source": source,
                           "index": 0, "title": clean_text(str(title or ""), TITLE_MAX),
                           "metadata": {}, "files": new})
    return stored


# ---- pictures from gates (SPEC-1003) ----------------------------------------------------------

def gate_folder(stem: str):
    """The pattern of the folders of one gate in one run: the `failed_first` prelude, the first
    attempt and its retries."""
    return re.compile(rf"{re.escape(stem)}(\.ff|\.r[0-9]+)?\Z")


def gate_folders(gates_dir, stem: str) -> list:
    """The existing folders of a gate, in the order they are read: `<stem>.ff`, `<stem>`, then
    `<stem>.r<n>`."""
    pattern = gate_folder(stem)
    try:
        names = os.listdir(Path(gates_dir) / GATE_PICTURES)
    except OSError:
        return []

    def order(name):
        suffix = pattern.match(name).group(1)
        if suffix in (None, ".ff"):
            return (1 if suffix is None else 0, 0)
        return (2, int(suffix[2:]))

    return [Path(gates_dir) / GATE_PICTURES / n
            for n in sorted(filter(pattern.match, names), key=order)]


def _remove(path: Path) -> None:
    """Remove a file, symlink or tree. Raises OSError."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def make_gate_folder(log_path: Path) -> Path | None:
    """The empty folder of the gate that logs to `log_path`, what was there removed; None when it
    cannot be cleared or made."""
    folder = Path(os.path.abspath(log_path.parent / GATE_PICTURES / log_path.stem))
    try:
        _remove(folder)
        for attempt in (1, 2, 3):       # a gate beside this one may remove the empty parent
            try:
                folder.mkdir(parents=True)
                return folder
            except FileNotFoundError:
                if attempt == 3:
                    raise
    except OSError:
        return None


def drop_empty_gate_folder(folder: Path) -> None:
    try:
        folder.rmdir()
        folder.parent.rmdir()
    except OSError:
        pass                            # not empty


def drop_gate_pictures(gates_dir, stem: str) -> None:
    """Remove every picture folder of a gate and its `.refused` file. Never raises."""
    parent = Path(gates_dir) / GATE_PICTURES
    for path in [*gate_folders(gates_dir, stem), parent / f"{stem}.refused"]:
        try:
            _remove(path)
        except OSError:
            pass
    try:
        parent.rmdir()
    except OSError:
        pass


def drop_run_pictures(gates_dir, seq: int) -> None:
    """Remove the picture entries of gate run `seq`: those of a failed remote run. Never raises."""
    for path in (Path(gates_dir) / GATE_PICTURES).glob(f"{seq:03d}-*"):
        try:
            _remove(path)
        except OSError:
            pass


def picture_name(name: str, ext: str) -> str:
    return clean_text(name, _NAME_MAX) or "picture" + ext


def read_gate_pictures(gates_dir, stem: str) -> tuple:
    """`(files, notes)` of the pictures of one gate in one run: at most `MAX_PER_GATE` distinct
    files, each `{folder, name, data, type, ext, sha256}`, and one note per refused entry. Never
    raises."""
    files, notes, seen = [], [], set()
    pictures = Path(gates_dir) / GATE_PICTURES
    for folder in gate_folders(gates_dir, stem):
        try:
            if folder.is_symlink():
                raise OSError("is a symlink")
            names = sorted(os.listdir(folder))
        except OSError as e:
            notes.append(f"{folder.name}: cannot be read: {e.strerror or e}")
            continue
        used = set()
        for raw in names:
            shown = clean_text(raw, _NAME_MAX)
            try:
                data, mime, ext = read_picture(pictures, f"{folder.name}/{raw}")
                sha = hashlib.sha256(data).hexdigest()
                if sha in seen:
                    continue
                if len(seen) >= MAX_PER_GATE:
                    raise Refused(f"over {MAX_PER_GATE} files per gate")
            except Refused as e:
                notes.append(f"{shown}: {e}")
                continue
            seen.add(sha)
            name = picture_name(raw, ext)
            if name in used:                # two names that clean to one
                name = f"{len(used)}-{name}"[:_NAME_MAX]
            used.add(name)
            files.append({"folder": folder.name, "name": name, "data": data, "type": mime,
                          "ext": ext, "sha256": sha})
    return files, notes[:_NOTES_MAX]


def hold_gate_pictures(gates_dir, stem: str, pictures, notes) -> None:
    """Write what a worker's `gate` frame sent of its pictures under `gates/pictures/`, every entry
    checked again, the refusals to `<stem>.refused`. The values are untrusted and nothing raises."""
    parent = Path(gates_dir) / GATE_PICTURES
    pattern = gate_folder(stem)
    refused, seen = [], set()
    if isinstance(notes, list) and all(isinstance(n, str) for n in notes):
        refused += notes[:_NOTES_MAX]
    elif notes is not None:
        refused.append("the worker's refusals are not a list of strings")
    if not isinstance(pictures, list):
        if pictures is not None:
            refused.append("the worker's pictures are not a list")
        pictures = []
    for i, entry in enumerate(pictures[:_NOTES_MAX]):     # a worker sends at most MAX_PER_GATE
        folder, name, data = (entry.get(k) for k in ("folder", "name", "data")) \
            if isinstance(entry, dict) else (None, None, None)
        if not all(isinstance(v, str) for v in (folder, name, data)):
            refused.append(f"worker picture {i}: not an entry with `folder`, `name` and `data`")
            continue
        shown = clean_text(name, _NAME_MAX)
        try:
            if not pattern.match(folder):
                raise Refused("names another folder")
            if name in ("", ".", "..") or "/" in name or "\0" in name or len(name) > _NAME_MAX:
                raise Refused("not a plain file name")
            if len(data) > (MAX_FILE_BYTES + 3) // 3 * 4:
                raise Refused(f"over {MAX_FILE_BYTES // (1024 * 1024)} MiB")
            raw = base64.b64decode(data, validate=True)
            if len(raw) > MAX_FILE_BYTES:
                raise Refused(f"over {MAX_FILE_BYTES // (1024 * 1024)} MiB")
            if _signature(raw) is None:
                raise Refused("not a PNG or JPEG file")
            sha = hashlib.sha256(raw).hexdigest()
            if sha not in seen and len(seen) >= MAX_PER_GATE:
                raise Refused(f"over {MAX_PER_GATE} files per gate")
            (parent / folder).mkdir(parents=True, exist_ok=True)
            _write_file(parent / folder / name, raw)
            seen.add(sha)
        except (OSError, ValueError) as e:      # `Refused` and `binascii.Error` are ValueErrors
            refused.append(f"{shown}: {getattr(e, 'strerror', None) or e}")
    if not refused:
        return
    try:
        parent.mkdir(parents=True, exist_ok=True)
        (parent / f"{stem}.refused").write_text(
            "".join(clean_text(n, _NOTE_MAX) + "\n" for n in refused[:_NOTES_MAX]),
            encoding="utf-8")
    except (OSError, ValueError):
        pass


def _refused_lines(gates_dir, stem: str) -> list:
    try:
        text = (Path(gates_dir) / GATE_PICTURES / f"{stem}.refused").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[:_NOTES_MAX]


def record_gate(cfg, state: dict, name: str, seq: int, gates_dir, *, head=None) -> str | None:
    """Keep the pictures gate `name` wrote in run `seq`, with one `gate` record, then remove its
    folders; they are kept when storing fails. Returns the run's info note text, None without a
    problem. Never raises."""
    stem = f"{seq:03d}-{name}"
    if not gate_folders(gates_dir, stem) \
            and not (Path(gates_dir) / GATE_PICTURES / f"{stem}.refused").is_file():
        return None
    notes, failed = [], False
    try:
        files, found = read_gate_pictures(gates_dir, stem)
        notes += _refused_lines(gates_dir, stem) + found
        if files:
            failed = _store_gate(cfg, state, name, seq, files, notes, head)
    except Exception as e:                  # noqa: BLE001 — a picture never changes a gate's result
        notes.append(f"attachments not recorded: {type(e).__name__}: {e}")
        failed = True
    if failed:                              # first, so the note's cut never loses it
        notes.insert(0, "the gate's pictures are kept in "
                        f"{Path(gates_dir) / GATE_PICTURES} ({stem})")
    else:
        drop_gate_pictures(gates_dir, stem)
    return clean_text(f"gate {name}: " + "; ".join(notes), _NOTE_MAX) if notes else None


def _store_gate(cfg, state, name, seq, files, notes, head) -> bool:
    """True when storing failed."""
    from . import store
    cid = state["id"]
    source = f"{cid}/gate-{seq:03d}-{name}"
    pdir = project_dir(cfg, state.get("project"))
    pdir.mkdir(parents=True, exist_ok=True)
    worktree = (state.get("repo") or {}).get("worktree")
    failed = False
    with store.attachments_lock(pdir):
        mine = [r for r in read_index(pdir)
                if r.get("campaign") == cid and r.get("owner") == "gate"]
        have = {f["sha256"] for r in mine if r.get("source") == source for f in r.get("files") or []}
        campaign_files = {f["sha256"]: f["bytes"] for r in mine for f in r.get("files") or []}
        new = []
        for f in files:
            sha, data = f["sha256"], f["data"]
            if sha in have:
                continue
            if sha not in campaign_files and \
                    sum(campaign_files.values()) + len(data) > MAX_GATE_BYTES:
                notes.append(f"{f['name']}: over {MAX_GATE_BYTES // (1024 * 1024)} MiB of gate "
                             "pictures per campaign")
                continue
            try:
                _write_file(pdir / (sha + f["ext"]), data)
            except OSError as e:
                notes.append(f"{f['name']}: could not be stored: {e.strerror or e}")
                failed = True
                continue
            campaign_files[sha] = len(data)
            new.append({"sha256": sha, "type": f["type"], "bytes": len(data),
                        "caption": f["name"], "role": "evidence", "name": f["name"]})
        if new:
            _append(pdir, {"schema": RECORD_SCHEMA, "ts": store.now_iso(),
                           "project": state.get("project"), "campaign": cid,
                           "idea": attachment_idea(state, worktree), "spec": state.get("spec_id"),
                           "run_id": f"gate-{seq:03d}", "persona": None, "head": head,
                           "owner": "gate", "source": source, "index": 0,
                           "title": clean_text(f"gate {name}, run {seq}", TITLE_MAX),
                           "metadata": {}, "files": new})
    return failed


def attachment_idea(state: dict, worktree) -> str | None:
    """The idea a record is indexed by: the campaign's, else its spec's `source_idea`."""
    idea = (state.get("idea") or {}).get("id")
    if idea:
        return idea
    try:
        path = Path(worktree) / (state.get("spec") or {})["rel_path"]
        fm, _ = split_frontmatter(path.read_text(encoding="utf-8"))
        value = link_value(fm or {}, "source_idea")
    except Exception:           # noqa: BLE001 — an unreadable spec never fails the run
        return None
    return None if value == "null" else value       # a quoted "null"


# ---- a run on a worker (SPEC-0995) ------------------------------------------------------------

def pack(tree, answer, run_dir) -> dict:
    """The `done` frame's `attachments`: the files `answer` names in the job `tree`, read with the
    rules of a local run and within what recording could accept. Never raises."""
    paths, blobs, notes = {}, {}, []
    try:
        notes += _setup_note(run_dir)
        clean, _found = sanitize(answer)
        in_run = total = 0
        for owner, _i, item in (_owners(clean) if isinstance(clean, dict) else []):
            taken = 0
            for att in item.get("attachments") or []:
                if taken >= MAX_PER_OWNER or in_run >= MAX_PER_RUN:
                    break                       # the coordinator applies the same limits itself
                path = att["path"]
                try:
                    data, _mime, _ext = read_picture(tree, path)
                    sha = hashlib.sha256(data).hexdigest()
                    if sha not in blobs:
                        if total + len(data) > MAX_SENT_BYTES:
                            raise Refused(f"over {MAX_SENT_BYTES // (1024 * 1024)} MiB "
                                          "per campaign")
                        total += len(data)
                        blobs[sha] = base64.b64encode(data).decode("ascii")
                except Refused as e:
                    paths[path] = {"refused": str(e)}
                    continue
                paths[path] = {"sha256": sha}
                taken += 1
                in_run += 1
    except Exception as e:                      # noqa: BLE001 — never changes the job's result
        notes.append(f"the pictures could not be packed: {type(e).__name__}: {e}")
    return {"paths": paths, "blobs": blobs, "notes": notes}


def _write_atomic(dest: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def hold(run_dir, sent) -> None:
    """Write what a worker sent (the frame's `attachments`, None from an old worker) into the run
    folder. The bytes are named by the checksum computed here. A problem is a note in the JSON
    file; never raises."""
    doc = {"sent": sent is not None, "paths": {}, "notes": []}
    try:
        run_dir = Path(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        if sent is not None:
            _hold_sent(run_dir / HELD_DIR, sent, doc)
        _write_atomic(run_dir / HELD_FILE, json.dumps(doc).encode("ascii"))
    except Exception:                           # noqa: BLE001 — never changes the run's result
        pass                                    # `record` notes a run with no readable file


def _hold_sent(folder: Path, sent, doc: dict) -> None:
    notes = doc["notes"]
    if not isinstance(sent, dict):
        notes.append("the worker's `attachments` value is not an object; dropped")
        return
    values = {}
    for key, kind in (("paths", dict), ("blobs", dict), ("notes", list)):
        value = sent.get(key, kind())
        if not isinstance(value, kind):
            notes.append(f"the worker's `{key}` value has the wrong type; dropped")
            value = kind()
        values[key] = value
    texts = [n for n in values["notes"] if isinstance(n, str)]
    if len(texts) != len(values["notes"]):
        notes.append("a worker note is not a string; dropped")
    notes += [clean_text(n, 500) for n in texts[:_NOTES_MAX]]
    for path, entry in values["paths"].items():
        if not isinstance(entry, dict):
            notes.append(f"{clean_text(path, _NAME_MAX)}: a malformed entry from the worker; "
                         "dropped")
            continue
        doc["paths"][path] = {k: v for k, v in entry.items()
                              if k in ("sha256", "refused") and isinstance(v, str)}
    written, total, over, bad = set(), 0, 0, 0
    wrong = 0
    for key, text in values["blobs"].items():   # a key is the worker's: only compared
        if not isinstance(text, str):
            bad += 1
            continue
        if len(text) > _B64_MAX:
            over += 1
            continue
        try:
            data = base64.b64decode(text, validate=True)
        except (ValueError, binascii.Error):
            bad += 1
            continue
        sha = hashlib.sha256(data).hexdigest()
        wrong += key != sha
        if sha in written:
            continue
        if len(data) > MAX_FILE_BYTES or len(written) >= MAX_PER_RUN \
                or total + len(data) > MAX_SENT_BYTES:
            over += 1
            continue
        try:
            folder.mkdir(exist_ok=True)
            _write_atomic(folder / sha, data)
        except OSError as e:
            notes.append(f"a picture sent by the worker could not be held: {e.strerror or e}")
            continue
        written.add(sha)
        total += len(data)
    if wrong:
        notes.append(f"checksum mismatch for {wrong} file(s) from the worker")
    if bad:
        notes.append(f"{bad} file(s) from the worker are not valid base64; dropped")
    if over:
        notes.append(f"{over} file(s) from the worker are over the size or count limits; dropped")


def drop_held(run_dir) -> None:
    """Remove the held bytes of a run. The JSON file stays."""
    shutil.rmtree(Path(run_dir) / HELD_DIR, ignore_errors=True)


def forget_held(run_dir) -> None:
    """Remove all that `hold` left in a run folder, before a local run starts in it."""
    drop_held(run_dir)
    try:
        (Path(run_dir) / HELD_FILE).unlink(missing_ok=True)
    except OSError:
        pass


class _Held:
    """Where the named files of a worker run come from: the run folder, never the worktree."""

    def __init__(self, run_dir):
        self.folder = Path(run_dir) / HELD_DIR if run_dir else None
        self.paths, self.sent, self.notes, self.readable = {}, False, [], False
        try:
            doc = json.loads((Path(run_dir) / HELD_FILE).read_text(encoding="utf-8"))
            self.paths, self.sent, self.notes = dict(doc["paths"]), bool(doc["sent"]), \
                [str(n) for n in doc["notes"]]
            self.readable = True
        except (OSError, ValueError, TypeError, KeyError):
            pass

    def missing(self) -> str:
        """The one note of a run that names files and has none held, else None."""
        if not self.readable:
            return NOT_HELD
        return None if self.sent else OLD_WORKER

    def read(self, path: str) -> tuple:
        entry = self.paths.get(path)
        if not isinstance(entry, dict):
            raise Refused("not sent by the worker")
        if "refused" in entry:
            raise Refused(f"refused on the worker: {clean_text(str(entry['refused']), 200)}")
        sha = entry.get("sha256")
        if not isinstance(sha, str) or not _SHA.match(sha):
            raise Refused("checksum mismatch")
        if not os.path.lexists(self.folder / sha):
            raise Refused("not sent by the worker")
        data, mime, ext = read_picture(self.folder, sha)
        if hashlib.sha256(data).hexdigest() != sha:
            raise Refused("checksum mismatch")
        return data, mime, ext


# ---- recording --------------------------------------------------------------------------------

def _owners(answer: dict) -> list:
    """`[(owner, index, item)]`: the findings with attachments or `metadata`, and every
    decision."""
    findings = answer.get("findings")
    out = [("finding", i, f) for i, f in enumerate(findings if isinstance(findings, list) else [])
           if isinstance(f, dict) and (f.get("attachments") or f.get("metadata"))]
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
    run on a `worker`, or one whose run folder holds what a worker sent, the named files come
    from those held bytes, which are removed once recorded. Never raises."""
    notes, decisions = _setup_note(run_dir) if run_dir else [], []
    held, keep = None, False
    try:
        if worker or (run_dir and (Path(run_dir) / HELD_FILE).is_file()):
            held = _Held(run_dir)
            notes += held.notes
        clean, found = sanitize(answer)
        notes += found
        owners = _owners(clean) if isinstance(clean, dict) else []
        for owner, _i, item in owners:
            if owner == "decision":             # listed even when the store cannot be written
                decisions.append({"title": item.get("title") or "",
                                  "reason": item.get("reason") or "",
                                  "metadata": item.get("metadata") or {}, "files": []})
        if owners:
            keep = _store(cfg, state, persona, run_id, owners, decisions, notes, held=held,
                          head=head, idea=idea)
    except Exception as e:                      # noqa: BLE001 — a bad attachment never fails a run
        notes.append(f"attachments not recorded: {type(e).__name__}: {e}")
        keep = True
    if held is not None and held.folder is not None and held.folder.is_dir():
        if keep:                        # first, so the note's cut never loses it
            notes.insert(0, f"the worker's pictures are kept in {held.folder}")
        else:
            drop_held(run_dir)
    note = clean_text("; ".join(notes), _NOTE_MAX) if notes else None
    return decisions, note


def _store(cfg, state, persona, run_id, owners, decisions, notes, *, held, head, idea) -> bool:
    """True when storing a file failed, so the held bytes of a worker run are kept."""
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
        campaign_files = {f["sha256"]: f["bytes"] for r in rows          # SPEC-1002: not
                          if r.get("campaign") == cid
                          and r.get("owner") not in ("attached", "gate")    # SPEC-1003: nor gates'
                          for f in r.get("files") or []}
        in_run = decision_n = 0
        failed, unfetched = False, None
        for owner, index, item in owners:
            old = done.get((run_id, owner, index))
            files, wanted = [], item.get("attachments") or []
            if old is not None and held is not None:    # a worker run's bytes may be gone by now
                files, wanted = old.get("files") or [], []
                in_run += len(files)
            for att in wanted:
                if held is not None and held.missing():
                    unfetched = held.missing()
                    continue
                shown = clean_text(att["path"], _NAME_MAX)
                try:
                    if len(files) >= MAX_PER_OWNER:
                        raise Refused(f"over {MAX_PER_OWNER} files per {owner}")
                    if in_run >= MAX_PER_RUN:
                        raise Refused(f"over {MAX_PER_RUN} files per run")
                    if held is not None:
                        data, mime, ext = held.read(att["path"])
                    elif not worktree:
                        raise Refused("the campaign has no worktree")
                    else:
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
                    failed = True
                    continue
                campaign_files[sha] = len(data)
                in_run += 1
                files.append({"sha256": sha, "type": mime, "bytes": len(data),
                              "caption": att.get("caption") or "",
                              "role": att.get("role") or "evidence",
                              "name": clean_text(os.path.basename(att["path"]), _NAME_MAX)})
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
                           "metadata": item.get("metadata") or {}, "files": files, **extra})
        if unfetched:
            notes.append(unfetched)
    return failed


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
