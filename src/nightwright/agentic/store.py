"""Campaign store (SPEC-0171): one directory per campaign under `<data_dir>/agentic/campaigns/`
holding an atomically written `state.json` and an append-only `ledger.jsonl`.

Writers take the campaign's `flock` (`.lock`) around every read-modify-write and every append,
so the loop and human commands can touch the same campaign at once. The queue is a scan of
`state.json` files — there is no second index to drift.

`item_lock` is reentrant within a process (SPEC-0176): a per-campaign `threading.RLock` plus a
depth counter take the `flock` only at depth 1, so the queue can append events while it holds
the lock for a read-modify-write. Across processes (or two fds in one process that bypass this
helper) the `flock` still excludes."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import marshal
import os
import re
import secrets
import shutil
import stat
import threading
from collections import OrderedDict
from contextlib import contextmanager, suppress
from pathlib import Path

from .. import jsonl_tail
from ..export import _atomic_write
from ..rules import INTERNAL_PROJECT
from . import codewatch
from . import readcache
from . import schemas as SC

TERMINAL_STATES = frozenset({"MERGED", "HANDED_OFF", "ABANDONED"})


# ---- paths ------------------------------------------------------------------------------

def agentic_dir(cfg) -> Path:
    return Path(cfg["data_dir"]) / "agentic"


def campaigns_dir(cfg) -> Path:
    return agentic_dir(cfg) / "campaigns"


def campaign_dir(cfg, campaign_id) -> Path:
    return campaigns_dir(cfg) / campaign_id


def runs_dir(cfg, campaign_id) -> Path:
    return campaign_dir(cfg, campaign_id) / "runs"


def gates_dir(cfg, campaign_id) -> Path:
    return campaign_dir(cfg, campaign_id) / "gates"


def campaign_tmp(cfg, campaign_id) -> Path:
    """Parent of every child's private `TMPDIR` (SPEC-0253)."""
    return campaign_dir(cfg, campaign_id) / "tmp"


def child_tmp(cfg, campaign_id, owner: str, *, create: bool = False,
              exclusive: bool = False) -> Path:
    """`TMPDIR` of one gate run (`gate-<seq:03d>`) or persona run (`run-<run_id>`). Several
    children of a campaign are alive at once (reviewers, adopted runs, a human's `nightwright gate
    run`), so each gets its own directory and only its owner removes it. `exclusive` makes
    the creation an atomic claim: `FileExistsError` when the directory already exists."""
    path = campaign_tmp(cfg, campaign_id) / _tmp_owner(owner)
    if create or exclusive:
        if campaign_tmp(cfg, campaign_id).is_symlink():
            raise ValueError(f"refusing to create {path}: {campaign_tmp(cfg, campaign_id)} "
                             "is a symlink")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir(exist_ok=not exclusive)
    return path


def _tmp_owner(owner) -> str:
    if not isinstance(owner, str) or not owner or owner in (".", "..") \
            or "/" in owner or "\\" in owner or "\0" in owner:
        raise ValueError(f"invalid tmp owner {owner!r}")
    return owner


def mark_tmp_owner(cfg, campaign_id, owner: str, *, pid: int, started) -> None:
    """SPEC-0887: the process marker `tmp/<owner>.json` of a gate run, beside its folder. A
    marker that cannot be written leaves the folder to the older removals."""
    try:
        _atomic_write(campaign_tmp(cfg, campaign_id) / f"{_tmp_owner(owner)}.json",
                      json.dumps({"pid": pid, "started": started}) + "\n")
    except OSError:
        pass


def clear_child_tmp(cfg, campaign_id, owner: str) -> bool:
    """Remove one child's tmp dir; refuses (ValueError) any target that is not strictly under
    `<campaign_dir>/tmp` — the campaign dir also holds `state.json` and `ledger.jsonl`."""
    root = campaign_dir(cfg, campaign_id).resolve() / "tmp"
    if root.is_symlink():                   # a link here would move the guard's root outside
        raise ValueError(f"refusing to remove under {root}: it is a symlink")
    target = root / _tmp_owner(owner)
    with suppress(OSError):
        (root / f"{target.name}.json").unlink()
    if target.is_symlink():
        target.unlink()
        return True
    resolved = target.resolve()
    if resolved == root or root not in resolved.parents:
        raise ValueError(f"refusing to remove {resolved}: not under {root}")
    if not resolved.exists():
        return False
    shutil.rmtree(resolved, ignore_errors=True)
    return True


def clear_campaign_tmp(cfg, campaign_id) -> bool:
    """Remove the whole `<campaign_dir>/tmp` tree (terminal states); refuses any other target."""
    cdir = campaign_dir(cfg, campaign_id).resolve()
    target = cdir / "tmp"
    if target.is_symlink():
        target.unlink()
        return True
    resolved = target.resolve()
    if resolved != cdir / "tmp" or not campaign_id:
        raise ValueError(f"refusing to remove {resolved}: not {cdir / 'tmp'}")
    if not resolved.exists():
        return False
    shutil.rmtree(resolved, ignore_errors=True)
    return True


def sweep_campaign_tmp(cfg, campaign_id) -> list[str]:
    """Residue of a killed runner: remove a child dir only when its owner is recorded finished
    (`gate-<seq>` with a `gate` event of that `gate_seq`, `run-<id>` with a `run.end`). An
    unfinished or unknown owner is left for the terminal-state removal. Returns the owners
    removed."""
    root = campaign_tmp(cfg, campaign_id)
    if root.is_symlink():
        return []
    try:
        names = [p.name for p in root.iterdir() if p.is_dir() and not p.is_symlink()]
    except OSError:
        return []
    if not names:
        return []
    gates, runs = set(), set()
    for ev in read_ledger(cfg, campaign_id, types=["gate", "run.end"]):
        if ev["type"] == "gate" and isinstance(ev.get("gate_seq"), int):
            gates.add(f"gate-{ev['gate_seq']:03d}")
        elif ev["type"] == "run.end" and ev.get("run_id"):
            runs.add(f"run-{ev['run_id']}")
    done = [n for n in sorted(names) if n in gates or n in runs]
    return [n for n in done if clear_child_tmp(cfg, campaign_id, n)]


def _state_path(cfg, campaign_id) -> Path:
    return campaign_dir(cfg, campaign_id) / "state.json"


def _ledger_path(cfg, campaign_id) -> Path:
    return campaign_dir(cfg, campaign_id) / "ledger.jsonl"


def now_iso(now=None) -> str:
    return (now or dt.datetime.now().astimezone()).isoformat(timespec="seconds")


# ---- ids and lifecycle ---------------------------------------------------------------------

def new_campaign_id(cfg, spec_id, now=None) -> str:
    """`<SPEC-ID>-<YYYYMMDD>-<4 hex>`; re-rolled while the directory exists."""
    day = (now or dt.datetime.now()).strftime("%Y%m%d")
    for _ in range(32):
        cid = f"{spec_id}-{day}-{secrets.token_hex(2)}"
        if not campaign_dir(cfg, cid).exists():
            return cid
    raise ValueError(f"could not mint a free campaign id for {spec_id}")


# `new_campaign_id` shape: `<prefix>-<YYYYMMDD>-<4 hex>`. The prefix is whatever was minted —
# a SPEC/IDEA id, a red-main `events._safe` name (dots and Unicode alphanumerics stay inside
# the id), or an outbound `PROJ-NNNN` whose project code may start with a digit (`3M-0001`).
# The date-hex suffix is the anchor. A trailing `.` still ends it (`(?![\w-])`); a word
# character or hyphen glued to either side stays inside the token and does not match.
_CID_SUFFIX_RE = re.compile(r"-\d{8}-[0-9a-f]{4}(?![\w-])")


def _id_char(ch: str) -> bool:
    """A character `new_campaign_id` / `events._safe` can put inside an id."""
    return ch.isalnum() or ch in "._-"


def _campaign_id_spans(text: str) -> list[list[str]]:
    """Each date-hex hit, longest token first, then each suffix that starts after a `.`.

    A `.` inside a minted id (`FIX-acme.io-…`) is part of the token. A `.` before an id
    (`.CID`, `sentence.CID`) is punctuation: the whole span is not a campaign, and the suffix
    after the dot is. Callers keep the longest suffix that exists, so a dotted id stays one
    mention. A word character or hyphen glued on the left is not stripped — that span is one
    token and does not resolve."""
    spans = []
    for match in _CID_SUFFIX_RE.finditer(text):
        i = match.start()
        while i > 0 and _id_char(text[i - 1]):
            i -= 1
        raw = text[i:match.end()]
        if raw[:1] == ".":
            raw = raw.lstrip(".")
        if not raw or not raw[0].isalnum():
            continue
        alts = [raw]
        start = 0
        while True:
            dot = raw.find(".", start)
            if dot < 0:
                break
            suffix = raw[dot + 1:]
            if suffix[:1].isalnum():
                alts.append(suffix)
            start = dot + 1
        spans.append(alts)
    return spans


def _contained_campaign_dir(cfg, campaign_id) -> Path | None:
    """The campaign directory when `campaign_id` is a single name under the campaigns root.

    Absolute paths, separators, `.` / `..`, and a symlink that resolves outside the root are
    not campaigns. Inherited event and message stamps pass through here so they cannot read
    or write outside the store (SPEC-0431)."""
    if not isinstance(campaign_id, str) or not campaign_id or campaign_id in (".", ".."):
        return None
    if "/" in campaign_id or "\\" in campaign_id or "\0" in campaign_id:
        return None
    if Path(campaign_id).is_absolute():
        return None
    root = campaigns_dir(cfg).resolve()
    try:
        target = (root / campaign_id).resolve()
    except (OSError, RuntimeError):
        return None
    if target == root or root not in target.parents:
        return None
    return target


def campaign_state(cfg, campaign_id) -> dict | None:
    """The campaign's state object, or None when it is missing, unreadable, outside the
    campaigns root, or not a JSON object. Inference accepts only this (SPEC-0431): a list,
    string, or other JSON value is not a campaign, and a non-string id is not an error."""
    if _contained_campaign_dir(cfg, campaign_id) is None:
        return None
    try:
        st = read_state(cfg, campaign_id)
    except (ValueError, OSError, TypeError):
        return None
    return st if isinstance(st, dict) else None


def sole_campaign_named(cfg, text) -> str | None:
    """The campaign id `text` names, iff it names exactly one distinct id that resolves to a
    readable campaign (SPEC-0431). Matches every id `new_campaign_id` mints, including red-main
    ids and outbound ids whose project code starts with a digit. A period before an id is
    punctuation (`.CID`, `sentence.CID`); a period inside a dotted id stays part of that id.
    Unknown, unreadable, or non-object candidates are dropped before counting; zero or
    two-or-more survivors give None. Pure read; never raises."""
    try:
        found = []
        seen = set()
        for alts in _campaign_id_spans(text or ""):
            chosen = next((cid for cid in alts if campaign_state(cfg, cid) is not None), None)
            if chosen is not None and chosen not in seen:
                seen.add(chosen)
                found.append(chosen)
        return found[0] if len(found) == 1 else None
    except Exception:
        return None


def create_campaign(cfg, state: dict, *, by="human") -> Path:
    """Create the directory (fails if it exists), write `state.json`, append the `open` event."""
    cid = state["id"]
    d = campaign_dir(cfg, cid)
    d.parent.mkdir(parents=True, exist_ok=True)
    d.mkdir()  # FileExistsError on a duplicate id — never silently reuse a campaign
    state = dict(state)
    state.setdefault("schema", "nw.campaign.v1")
    state.setdefault("created_at", now_iso())
    lean_off = []
    if "lean" not in state:                # SPEC-0553: pin the lean flags once, at open
        from . import tiers as T
        req = state.get("lean_request")    # SPEC-0558: the campaign's own opt-in wins
        flags, lean_off = T.effective_lean(cfg, state.get("project"), request=req)
        if any(flags.values()) or lean_off or req is not None:
            state["lean"] = flags
    write_state(cfg, cid, state)
    repo = state.get("repo") or {}
    sizing = state.get("sizing") or {}
    append_event(cfg, cid, "open", {
        "spec_id": state.get("spec_id"), "project": state.get("project"),
        "profile": state.get("profile"), "base": repo.get("base"),
        "base_sha": repo.get("base_sha_at_open"), "worktree": repo.get("worktree"),
        "branch": repo.get("branch"),
        **({"size": sizing.get("size"), "tone": sizing.get("tone"),       # SPEC-0219
            "profile_source": sizing.get("source"), "profile_reason": sizing.get("reason")}
           if sizing else {}),
        **({"profile_sources": state["profile_sources"]}              # SPEC-0238
           if state.get("profile_sources") else {}),
        "admission": state.get("admission"),                              # SPEC-0243
        "nw_sha": codewatch.code_sha(),                                   # SPEC-0397
        "profile_sha256": state.get("profile_sha256"),
        **({"kind": "merge", "merge_branch": (state.get("merge") or {}).get("branch")}
           if state.get("kind") == "merge" else {}),               # SPEC-0233
        **({"docs_only": True} if (state.get("merge") or {}).get("docs_only") else {}),  # SPEC-0234
        **({"lean": state["lean"]} if "lean" in state else {}),        # SPEC-0553
        **({"lean_off": lean_off} if lean_off else {}),
        **({"lean_request": state["lean_request"]}                    # SPEC-0558
           if state.get("lean_request") is not None else {}),
        **({"cohort": state["cohort"]} if state.get("cohort") else {}),
    }, by=by)
    return d


def read_state(cfg, campaign_id) -> dict:
    path = _state_path(cfg, campaign_id)
    if not path.is_file():
        raise ValueError(f"no campaign {campaign_id!r} under {campaigns_dir(cfg)}")
    return json.loads(path.read_text(encoding="utf-8"))


def write_state(cfg, campaign_id, state: dict, *, place: bool = False) -> None:
    """Atomic replace (mkstemp + os.replace via export._atomic_write); stamps `updated_at`.
    SPEC-0802: the stored `place` in the queue stays unless `place` says the caller sets it, so
    that a tick holding an older state never writes an old place back."""
    state = dict(state)
    if not place:
        try:
            stored = json.loads(_state_path(cfg, campaign_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = None
        if stored is not None:
            state.pop("place", None)
            if "place" in stored:
                state["place"] = stored["place"]
    state["updated_at"] = now_iso()
    _atomic_write(_state_path(cfg, campaign_id),
                  json.dumps(state, indent=2, ensure_ascii=False) + "\n")


_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, tuple[threading.RLock, dict]] = {}   # lock file path -> (rlock, {"depth", "fd"})


def _process_lock(path: Path):
    with _LOCKS_GUARD:
        entry = _LOCKS.get(str(path))
        if entry is None:
            entry = (threading.RLock(), {"depth": 0, "fd": None})
            _LOCKS[str(path)] = entry
        return entry


@contextmanager
def _flocked(lock_file: Path):
    """Process RLock + exclusive `flock` on `lock_file`, reentrant within the process."""
    rlock, meta = _process_lock(lock_file)
    with rlock:
        if meta["depth"] == 0:
            fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except BaseException:
                os.close(fd)
                raise
            meta["fd"] = fd
        meta["depth"] += 1
        try:
            yield
        finally:
            meta["depth"] -= 1
            if meta["depth"] == 0:
                fd, meta["fd"] = meta["fd"], None
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)


def attachments_lock(project_dir):
    """SPEC-0993: the lock of one project's attachment index (an existing directory)."""
    return _flocked(Path(project_dir) / ".lock")


@contextmanager
def item_lock(cfg, campaign_id):
    """Exclusive `flock` on `campaigns/<id>/.lock` for the duration of the block. Reentrant
    within the process: nested use by the same thread re-enters the RLock and leaves the
    single `flock` in place; other threads wait on the RLock; other processes wait on the
    `flock`."""
    d = campaign_dir(cfg, campaign_id)
    d.mkdir(parents=True, exist_ok=True)
    with _flocked(d / ".lock"):
        yield


@contextmanager
def waive_lock(cfg, campaign_id):
    """Exclusive lock on `campaigns/<id>/.waive.lock` (SPEC-0540): one `waive-advisory` apply
    at a time. Taken before `item_lock` and the decisions lock, never inside them."""
    d = campaign_dir(cfg, campaign_id)
    d.mkdir(parents=True, exist_ok=True)
    with _flocked(d / ".waive.lock"):
        yield


@contextmanager
def remainders_lock(cfg, campaign_id):
    """Exclusive lock on `campaigns/<id>/.remainders.lock` (SPEC-0702), held around each
    read-modify-write of `remainders.json`. Taken inside `item_lock`, never around it."""
    d = campaign_dir(cfg, campaign_id)
    d.mkdir(parents=True, exist_ok=True)
    with _flocked(d / ".remainders.lock"):
        yield


@contextmanager
def add_lock(cfg):
    """Queue-wide exclusive lock on `<agentic>/add.lock` (SPEC-0209): held around the
    duplicate re-check and `create_campaign` of `nw queue add`, so two concurrent adds of the
    same spec or idea create exactly one campaign. Built like `item_lock`."""
    d = agentic_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    with _flocked(d / "add.lock"):
        yield


@contextmanager
def order_lock(cfg):
    """SPEC-0802: taken before any item lock by whatever writes a place in the queue."""
    d = agentic_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    with _flocked(d / "order.lock"):
        yield


# ---- ledger ----------------------------------------------------------------------------

_SEQ_TAIL = 16              # records with a seq that `_last_seq` compares


def _last_seq(path: Path) -> int:
    """The highest `seq` among the last `_SEQ_TAIL` records that have one (0 when empty or
    missing), read from the end. Re-read under the lock on every append, so a truncated or
    foreign last line can never make seq go backwards."""
    if not path.is_file():
        return 0
    seen = [0]

    def enough(rec) -> bool:
        if isinstance(rec.get("seq"), int):
            seen.append(rec["seq"])
        return len(seen) > _SEQ_TAIL

    jsonl_tail.last_record(path, accept=enough)
    return max(seen)


EVENT_UID_SCAN = 200          # SPEC-0341: how far back `append_event` looks for an `event_uid`


def _stamp_finding(cfg, campaign_id, rec: dict) -> None:
    """SPEC-0408: a `finding` always carries `run_id` (None when no persona run produced it)
    and `key` (`followups.finding_key`, the follow-up key). An explicit value is kept; when
    the campaign state cannot be read the key is left out rather than failing the append."""
    rec.setdefault("run_id", None)
    if "key" in rec:
        return
    from . import followups                  # imports queue, which imports this module
    try:
        spec_id = read_state(cfg, campaign_id).get("spec_id")
    except (ValueError, OSError):            # ValueError includes JSONDecodeError
        return
    try:
        rec["key"] = followups.finding_key(spec_id, rec.get("title"), rec.get("files"))
    except (TypeError, ValueError):          # e.g. `files` is not a list: leave the key off
        return


def append_event(cfg, campaign_id, type, payload=None, *, by="tick") -> dict:
    """Append one `nw.ledger.event.v1` line `{schema, ts, seq, campaign, type, by, **payload}`
    under the campaign lock, with `O_APPEND` and a single `write()` so lines never interleave.
    The record is validated first (SPEC-0192): an unknown type or a missing per-type key
    raises ValueError and nothing is written. SPEC-0341: a payload carrying `event_uid` is
    skipped (the existing record is returned) when that uid is already among the ledger's
    last `EVENT_UID_SCAN` entries; a payload without one is appended with no scan."""
    path = _ledger_path(cfg, campaign_id)
    with item_lock(cfg, campaign_id):
        uid = (payload or {}).get("event_uid")
        if uid is not None:
            for old in reversed(read_ledger(cfg, campaign_id, tail=EVENT_UID_SCAN)):
                if old.get("event_uid") == uid:
                    return old
        rec = {"schema": SC.LEDGER_SCHEMA, "ts": now_iso(), "seq": _last_seq(path) + 1,
               "campaign": campaign_id, "type": type, "by": by}
        rec.update(payload or {})
        if type == "finding":
            _stamp_finding(cfg, campaign_id, rec)
        problems = SC.ledger_problems(rec)
        if problems:
            raise ValueError(f"invalid ledger event for {campaign_id}: {'; '.join(problems)}")
        line = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    if type in ("run.end", "gate"):                 # SPEC-0884: a memory kill goes to the journal
        from . import oom_notes                     # imports this module
        oom_notes.note(cfg, campaign_id, type, rec)
    if type == "run.end" and rec.get("run_id"):     # SPEC-0253: the run's result is recorded
        from . import gate_jobs                     # SPEC-0798: imports this module
        gate_jobs.cancel_agent_jobs(cfg, campaign_id, rec["run_id"])
        try:
            clear_child_tmp(cfg, campaign_id, f"run-{rec['run_id']}")
        except ValueError:
            pass
    return rec


def read_ledger(cfg, campaign_id, *, types=None, tail=None) -> list[dict]:
    """Events in file order; unparseable lines (e.g. a truncated last line) are skipped."""
    path = _ledger_path(cfg, campaign_id)
    if not path.is_file():
        return []
    out = []
    wanted = set(types) if types else None
    with open(path, encoding="utf-8") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if wanted and rec.get("type") not in wanted:
                continue
            out.append(rec)
    if tail:
        out = out[-tail:]
    return out


_SHARED_LEDGERS: OrderedDict = OrderedDict()     # path -> ((size, mtime_ns, inode), events)
_SHARED_LEDGERS_MAX = 256
_SHARED_LOCK = threading.Lock()


def shared_ledger(cfg, campaign_id) -> list[dict]:
    """`read_ledger`'s events, parsed again only when the file's signature moves (SPEC-0705). The
    list and its events are shared: callers must not change them. The signature is taken before
    the read, so a write during it is seen by the next call."""
    path = str(_ledger_path(cfg, campaign_id))
    try:
        stt = os.stat(path)
    except OSError:
        return read_ledger(cfg, campaign_id)
    sig = (stt.st_size, stt.st_mtime_ns, stt.st_ino)
    with _SHARED_LOCK:
        hit = _SHARED_LEDGERS.get(path)
        if hit and hit[0] == sig:
            _SHARED_LEDGERS.move_to_end(path)
            return hit[1]
    rows = read_ledger(cfg, campaign_id)
    with _SHARED_LOCK:
        _SHARED_LEDGERS[path] = (sig, rows)
        _SHARED_LEDGERS.move_to_end(path)
        while len(_SHARED_LEDGERS) > _SHARED_LEDGERS_MAX:
            _SHARED_LEDGERS.popitem(last=False)
    return rows


# ---- listing ----------------------------------------------------------------------------

_STATE_CACHE: dict = {}      # SPEC-0372: path -> (signature, marshalled state, filter keys)
# SPEC-0697: the on-disk index of terminal campaigns, `{dir name: [*signature, state, project,
# spec_id, idea_id, passed post-merge checks]}`, lets a listing reject one without parsing its
# state.json.
_INDEX_VERSION = 2
_INDEX_KEYS = ("state", "project", "spec_id", "idea_id", "passed")


def filter_keys(st: dict) -> dict:
    idea = st.get("idea")
    return {"state": st.get("state"), "project": st.get("project"), "spec_id": st.get("spec_id"),
            "idea_id": (idea.get("id") if isinstance(idea, dict) else None) or st.get("idea_id"),
            "passed": [[st.get("id"), r["idea_id"], r.get("key")] for r in st.get("deferrals") or []
                       if isinstance(r, dict) and r.get("passed") and r.get("idea_id")]}


def _load_state_cached(p, sig, keep=None):
    """`(state, filter keys)`, parsing `state.json` only when its signature changed; each caller
    gets a private deep copy. `nw queue watch` lists every campaign several times per refresh.
    `keep` is given the keys; a rejected state is None and is not copied (SPEC-0687)."""
    hit = _STATE_CACHE.get(p)
    if hit and hit[0] == sig:
        if keep is not None and hit[2] is not None and not keep(hit[2]):
            return None, hit[2]
        return marshal.loads(hit[1]), hit[2]
    with open(p, encoding="utf-8") as f:
        st = json.loads(f.read())
    keys = filter_keys(st) if isinstance(st, dict) else None
    _STATE_CACHE[p] = (sig, marshal.dumps(st), keys)
    if keep is not None and keys is not None and not keep(keys):
        return None, keys
    return st, keys


_LISTING = threading.local()


@contextmanager
def one_listing(*, hold_terminal=False):
    """For one read-only view on this thread, scan the campaigns once (SPEC-0705): every
    `list_campaigns` inside filters that scan. The states are shared, so callers must not change
    them. `hold_terminal` (SPEC-0724) also keeps unchanged terminal states parsed for the next
    such view; the outermost view decides."""
    outer = getattr(_LISTING, "memo", None)
    _LISTING.memo = {_HOLD: hold_terminal} if outer is None else outer
    try:
        yield
    finally:
        _LISTING.memo = outer


def list_campaigns(cfg, *, include_terminal=False, project=None, spec_id=None,
                   state=None, idea_id=None, slim=False) -> list[dict]:
    """Scan `campaigns/*/state.json`, newest first by `created_at`. Hides terminal states
    unless `include_terminal`; optional exact filters on project / spec_id / state, and on the
    source idea (case ignored). With `slim` a terminal state may lack its `BULKY` fields."""
    root = campaigns_dir(cfg)
    if not root.is_dir():
        return []
    def keep(st) -> bool:                   # `st`: the filter keys of one campaign
        if idea_id and str(st.get("idea_id") or "").strip().upper() != idea_id.strip().upper():
            return False
        if not include_terminal and st.get("state") in TERMINAL_STATES:
            return False
        if project and (st.get("project") or INTERNAL_PROJECT) != project:   # old states: wt's own
            return False
        if spec_id and st.get("spec_id") != spec_id:
            return False
        return not state or st.get("state") == state

    memo = getattr(_LISTING, "memo", None)
    if slim and not (memo and memo.get(_HOLD)):         # a holding view has them parsed
        entries = _entries(cfg, root, _load_state_cached) if memo is None \
            else _listed_once(cfg, root, memo)
        _slim_down(cfg, root, entries)
        return _newest_first(st for e in entries
                             if keep(e.keys) and (st := e.slim or e.state()))
    if memo is None:
        return _newest_first(_scan(cfg, root, keep))
    return _newest_first(st for e in _listed_once(cfg, root, memo)
                         if keep(e.keys) and (st := e.state()))


def _newest_first(states) -> list[dict]:
    return sorted(states, key=lambda s: (s.get("created_at") or "", s.get("id") or ""),
                  reverse=True)


_HELD_STATES: dict = {}      # SPEC-0724: path -> (signature, terminal state, filter keys)
_HOLD = "hold terminal"      # the `one_listing` memo's flag; its other keys are campaign dirs


def _load_state_held(p, sig, keep=None):
    """`_load_state_cached` that keeps each parsed terminal state between listings while its file
    signature holds. The states are shared, so only a `one_listing` view that asks gets them."""
    hit = _HELD_STATES.get(p)
    if hit is None or hit[0] != sig:
        st, keys = _load_state_cached(p, sig)
        if keys is None or keys["state"] not in TERMINAL_STATES:
            _HELD_STATES.pop(p, None)
            return (st if keep is None or keys is None or keep(keys) else None), keys
        hit = _HELD_STATES[p] = (sig, st, keys)
    return (hit[1] if keep is None or keep(hit[2]) else None), hit[2]


class _Entry:
    """One campaign of a listing. A terminal one the index vouches for is parsed only when a filter
    keeps it (SPEC-0697)."""
    __slots__ = ("keys", "name", "sig", "slim", "_path", "_load", "_state")

    def __init__(self, keys, name, path, sig, load, state=None):
        self.keys, self.name, self.sig, self.slim = keys, name, sig, None
        self._path, self._load, self._state = path, load, state

    def state(self) -> dict | None:
        """The state, or None when the file has become unreadable since it was listed."""
        if self._state is None and self._load is not None:
            try:
                self._state = self._load(self._path, self.sig)[0]
            except (FileNotFoundError, ValueError):
                pass
            self._load = None
        return self._state


def _scan(cfg, root, keep=None) -> list[dict]:
    entries = _entries(cfg, root, _load_state_cached, keep)
    return [st for e in entries if (st := e.state()) is not None]


def _entries(cfg, root, load, keep=None):
    """An `_Entry` per readable campaign that `keep` accepts; saves the terminal index."""
    index_path = readcache.cache_file(cfg, "terminal-index", _INDEX_VERSION, root)
    index, fresh, out = readcache.load(index_path), {}, []
    with os.scandir(root) as entries:       # plain strings: followers run this every poll
        found = [(e.name, os.path.join(e.path, "state.json")) for e in entries]
    for name, p in found:
        try:
            stt = os.stat(p)
        except OSError:
            continue
        if not stat.S_ISREG(stt.st_mode):
            continue
        sig = [stt.st_mtime_ns, stt.st_size, stt.st_ino]
        row = index.get(name)
        if (isinstance(row, list) and len(row) == 3 + len(_INDEX_KEYS) and row[:3] == sig
                and row[3] in TERMINAL_STATES):
            fresh[name] = row
            keys = dict(zip(_INDEX_KEYS, row[3:]))
            if keep is None or keep(keys):
                out.append(_Entry(keys, name, p, sig, load))
            continue
        try:
            st, keys = load(p, sig, keep)
        except ValueError:
            continue
        if keys is not None and keys["state"] in TERMINAL_STATES:
            fresh[name] = [*sig, *(keys[k] for k in _INDEX_KEYS)]
        if st is not None and keys is not None:
            out.append(_Entry(keys, name, p, sig, None, st))
    if fresh != index:
        readcache.save(index_path, fresh)
    return out


# SPEC-0697: reports of the last gate and review, nine tenths of the states of finished campaigns.
# No listing reads them.
BULKY = ("last_gate", "last_review", "last_green_loop", "last_verdict", "packet_prev",
         "review_carry")
_SLIM_VERSION = 1            # bump when `BULKY` changes


def _slim_down(cfg, root, entries) -> None:
    """Give every terminal entry its `slim` state, from one cache file for all of them."""
    todo = [e for e in entries if e.keys["state"] in TERMINAL_STATES and e.slim is None]
    if not todo:
        return
    path = readcache.cache_file(cfg, "terminal-slim", _SLIM_VERSION, root)
    saved, fresh, changed = readcache.load(path), {}, False
    for e in todo:
        row = saved.get(e.name)
        if not (isinstance(row, list) and len(row) == 2 and row[0] == e.sig
                and isinstance(row[1], dict)):
            state = e.state()
            if state is None:
                continue
            row, changed = [e.sig, {k: v for k, v in state.items() if k not in BULKY}], True
        fresh[e.name], e.slim = row, row[1]
    if changed or len(fresh) != len(saved):
        readcache.save(path, fresh)


def listing_keys(cfg) -> list[dict]:
    """`{state, project, spec_id, idea_id, passed}` of every campaign, terminal ones included,
    without parsing an unchanged terminal state (SPEC-0697). `passed` holds `[campaign id, idea id,
    check key]` per passed post-merge record (SPEC-0810)."""
    root = campaigns_dir(cfg)
    if not root.is_dir():
        return []
    memo = getattr(_LISTING, "memo", None)
    if memo is None:
        return [e.keys for e in _entries(cfg, root, _load_state_cached)]
    return [e.keys for e in _listed_once(cfg, root, memo)]


def _listed_once(cfg, root, memo) -> list:
    if str(root) not in memo:
        load = _load_state_held if memo.get(_HOLD) else _load_state_cached
        memo[str(root)] = _entries(cfg, root, load)
    return memo[str(root)]


def active_campaign_for_spec(cfg, spec_id, project=None) -> dict | None:
    """The one non-terminal campaign for `spec_id`, or None. Spec ids are per project
    (SPEC-0327): with `project`, only that project's campaigns count."""
    hits = list_campaigns(cfg, spec_id=spec_id, project=project)
    return hits[0] if hits else None


def resolve_campaign_ref(cfg, ref: str) -> tuple[str, bool]:
    """(campaign id, resolved_from_spec) for a campaign id or a spec id (SPEC-0577). A real
    campaign id always means that campaign. A spec id resolves to its newest non-terminal
    campaign, else its newest terminal one; ValueError when nothing matches or when that tier
    spans more than one project (spec ids are per project, SPEC-0327)."""
    if campaign_state(cfg, ref) is not None:
        return ref, False
    d = _contained_campaign_dir(cfg, ref)
    if d is not None and (d / "state.json").is_file():     # a real campaign, unreadable state:
        try:                                               # report the read error, not "no campaign"
            read_state(cfg, ref)
        except (ValueError, OSError) as e:
            raise ValueError(f"campaign {ref!r} has an unreadable state.json: {e}")
        raise ValueError(f"campaign {ref!r} has an unreadable state.json (not a JSON object)")
    rows = list_campaigns(cfg, include_terminal=True, spec_id=ref) if isinstance(ref, str) else []
    if not rows:
        raise ValueError(f"no campaign {ref!r} (not a campaign id, and no campaign has that spec id)")
    open_rows = [r for r in rows if r.get("state") not in TERMINAL_STATES]
    pool = open_rows or rows
    if len({r.get("project") or INTERNAL_PROJECT for r in pool}) > 1:
        listing = ", ".join(f"{r['id']} ({r.get('project') or INTERNAL_PROJECT}, {r.get('state')})"
                            for r in pool)
        raise ValueError(f"spec {ref!r} has campaigns in more than one project; "
                         f"use a campaign id: {listing}")
    return pool[0]["id"], True
