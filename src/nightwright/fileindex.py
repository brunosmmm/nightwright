"""A disposable SQLite index of what the read commands extract from org and spec files (SPEC-0700).

The files stay the source of truth. One row holds one extracted value of one file, keyed by
`(kind, absolute path, shape)` and stamped with the file's stat signature; a row whose signature
is not the file's current one is ignored and replaced. `shape` is whatever else decides the value
(org keywords). The database's file name carries the schema and a hash of the sources that do the
extracting, so installs and checkouts of different versions never read each other's rows.

Nothing here raises for the index's sake: a missing, corrupt, locked or unwritable database means
the caller reads the file. Off until a config is loaded (`use`); `NW_INDEX=0` keeps it off."""
from __future__ import annotations

import atexit
import datetime as dt
import hashlib
import json
import os
import threading
import time
from pathlib import Path

OFF_ENV = "NW_INDEX"
_SCHEMA = 1
_BUSY_MS = 100
_RETRY_S = 30.0             # after an error, how long this process does without the index
_PENDING_S = 5.0          # or this long, in a process that keeps running
_BATCH = 256                # values kept in memory before one short transaction stores them
_KEEP_DAYS = 14             # rows (and other versions' databases: `_KEEP_DB_DAYS`) older than this go
_KEEP_DB_DAYS = 3
# A file changed this recently is not stored: two writes within one timestamp tick could leave a
# stale row (as SPEC-0652).
MIN_AGE_NS = 100_000_000
_CORRUPT = {1, 11, 26}      # SQLITE_ERROR (not our tables), SQLITE_CORRUPT, SQLITE_NOTADB
_SOURCES = ("fileindex.py", "specmeta.py", "yamlio.py", "org.py", "topics.py", "explore.py",
            "identity.py", "idea_ext.py", "org_write.py")


def _source_hash():
    """Taken at import, so a long-running process never stamps old results with newer sources."""
    digest = hashlib.sha256()
    try:
        for name in _SOURCES:
            digest.update(Path(__file__).with_name(name).read_bytes())
    except OSError:
        return None
    return digest.hexdigest()


_SOURCE_HASH = _source_hash()
_lock = threading.RLock()
_root = None                # the cache dir in use
_conn = None
_conn_path = None
_off_until = 0.0
_resets = 0
_pending_since = 0.0
_pending: dict = {}         # (kind, path, shape) -> (signature, value); encoded when stored
_leaked: list = []


def _forked():
    """A child starts with its own lock and connection. The inherited connection is kept
    referenced: SQLite must not close it in the child."""
    global _lock, _conn
    _lock = threading.RLock()
    if _conn is not None:
        _leaked.append(_conn)
        _conn = None
    _pending.clear()


os.register_at_fork(after_in_child=_forked)


def use(cache_dir) -> None:
    """Keep the index under `cache_dir` from now on; None turns it off."""
    global _root, _conn, _off_until, _resets
    root = os.fspath(cache_dir) if cache_dir else None
    with _lock:
        if root != _root:
            flush()
            if _conn is not None:
                _conn.close()
            _root, _conn, _off_until, _resets = root, None, 0.0, 0


def db_path():
    """The database file, or None when the index is off."""
    if _root is None or _SOURCE_HASH is None or os.environ.get(OFF_ENV) == "0":
        return None
    return os.path.join(_root, "index", f"files-v{_SCHEMA}-{_stamp()}.sqlite3")


def dist_version(name):
    """The installed version of package `name`, or None. Read from its dist-info directory's name:
    importing `importlib.metadata` costs more than most lookups the index serves."""
    import importlib.util
    try:
        site = Path(importlib.util.find_spec(name).origin).parent.parent
        found = [d for d in os.listdir(site)
                 if d.startswith(name + "-") and d.endswith(".dist-info")]
        if len(found) == 1:
            return found[0][len(name) + 1:-len(".dist-info")]
    except (AttributeError, TypeError, ValueError, OSError):
        pass
    from importlib import metadata
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


_stamp_memo = None


def _stamp():
    global _stamp_memo
    if _stamp_memo is None:
        import yaml
        text = f"{_SOURCE_HASH} orgparse {dist_version('orgparse')} yaml {yaml.__version__}"
        _stamp_memo = hashlib.sha256(text.encode()).hexdigest()[:12]
    return _stamp_memo


def signature(st) -> str:
    return f"{st.st_mtime_ns}.{st.st_ctime_ns}.{st.st_size}.{st.st_ino}"


# ---- connection -----------------------------------------------------------------------------

def _connect(path):
    import sqlite3
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    conn = sqlite3.connect(path, timeout=_BUSY_MS / 1000, isolation_level=None,
                           check_same_thread=False)
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("CREATE TABLE IF NOT EXISTS files (kind TEXT, path TEXT, shape TEXT, "
                         "sig TEXT, day INTEGER, value BLOB, PRIMARY KEY (kind, path, shape))")
            conn.execute("CREATE TABLE IF NOT EXISTS pruned (day INTEGER)")
            conn.execute(f"PRAGMA user_version={_SCHEMA}")
            conn.execute("COMMIT")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn
    except BaseException:
        conn.close()
        raise


def _connection():
    global _conn, _conn_path
    path = db_path()
    if path is None or time.monotonic() < _off_until:
        return None
    if _conn is not None and _conn_path != path:
        _conn.close()
        _conn = None
    if _conn is None:
        _conn_path = path
        inode = _inode(path)
        try:
            _conn = _connect(path)
        except Exception as exc:                    # noqa: BLE001 - the files answer instead
            _failed(exc, inode)
    return _conn


def _inode(path):
    try:
        return os.stat(path).st_ino
    except OSError:
        return None


def _failed(exc, inode=None) -> None:
    """Drop the connection and do without for a while. A corrupt database is deleted, and once
    per process a new one is started right away."""
    global _conn, _off_until, _resets
    conn, _conn = _conn, None
    if conn is not None:
        try:
            conn.close()
        except Exception:                           # noqa: BLE001
            pass
    _off_until = time.monotonic() + _RETRY_S
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None and code & 0xFF in _CORRUPT:
        _delete(_conn_path, inode)
        _resets += 1
        if _resets == 1:
            _off_until = 0.0


def _delete(path, inode=None) -> None:
    """Remove a database, unless another process has already replaced the one with `inode`. The
    database goes last: whoever opens it before that still finds the old one."""
    import fcntl
    try:
        with open(os.path.join(os.path.dirname(path), "reset.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if inode is not None and _inode(path) != inode:
                return
            for name in (path + "-wal", path + "-shm", path):
                if os.path.exists(name):
                    os.unlink(name)
    except OSError:
        pass


# ---- rows -----------------------------------------------------------------------------------

def get(kind, path, shape, sig):
    """The stored value of `path` when it was stored with the signature `sig`, or None."""
    if db_path() is None:
        return None
    with _lock:
        conn = _connection()
        if conn is None:
            return None
        try:
            row = conn.execute("SELECT value FROM files WHERE kind=? AND path=? AND shape=? AND "
                               "sig=?", (kind, os.path.abspath(path), shape, sig)).fetchone()
        except Exception as exc:                    # noqa: BLE001
            _failed(exc)
            return None
    try:
        return None if row is None else decode(row[0])
    except Exception:                               # noqa: BLE001 - a damaged row is replaced
        return None


def put(kind, path, shape, sig, value) -> None:
    """Keep `value`, which the caller no longer changes. It is stored with the next batch or at
    exit; a value that would not come back equal is not stored."""
    global _pending_since
    if db_path() is None:
        return
    with _lock:
        if not _pending:
            _pending_since = time.monotonic()
        _pending[(kind, os.path.abspath(path), shape)] = (sig, value)
        if len(_pending) >= _BATCH or time.monotonic() - _pending_since > _PENDING_S:
            flush()


def settled(st, started_ns) -> bool:
    """Whether a file with stat `st`, read from `started_ns` on, may be stored."""
    return started_ns - st.st_mtime_ns >= MIN_AGE_NS


def cached(kind, path, shape, compute):
    """`compute()` for the file at `path`, from the index while the file is unchanged. An error
    of `compute` (or of stat) is the caller's, and nothing is kept."""
    if db_path() is None:
        return compute()
    started = time.time_ns()
    st = os.stat(path)
    sig = signature(st)
    value = get(kind, path, shape, sig)
    if value is None:
        value = compute()
        if settled(st, started) and signature(os.stat(path)) == sig:
            put(kind, path, shape, sig, value)
    return value


def flush() -> None:
    """Store what is pending in one transaction; given up when another writer holds the lock."""
    with _lock:
        if not _pending:
            return
        rows, day = [], int(time.time() // 86400)
        for key, (sig, value) in _pending.items():
            try:
                rows.append((*key, sig, day, encode(value)))
            except Exception:                       # noqa: BLE001 - not a storable value
                pass
        _pending.clear()
        conn = _connection()
        if conn is None or not rows:
            return
        inode = _inode(_conn_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("INSERT OR REPLACE INTO files (kind, path, shape, sig, day, value) "
                             "VALUES (?,?,?,?,?,?)", rows)
            _prune(conn, day)
            conn.execute("COMMIT")
        except Exception as exc:                    # noqa: BLE001
            _failed(exc, inode)


atexit.register(flush)


def _prune(conn, today) -> None:
    """Once a day: drop rows of vanished files and old rows, and other versions' old databases."""
    if (conn.execute("SELECT max(day) FROM pruned").fetchone()[0] or 0) >= today:
        return
    conn.execute("DELETE FROM pruned")
    conn.execute("INSERT INTO pruned VALUES (?)", (today,))
    conn.execute("DELETE FROM files WHERE day < ?", (today - _KEEP_DAYS,))
    gone = [row for row in conn.execute("SELECT DISTINCT kind, path FROM files").fetchall()
            if not os.path.exists(row[1])]
    # SPEC-0999: by the key's first columns. `path` alone is no index, so each delete read the
    # whole table: a run pane viewer spent minutes here, deaf to SIGTERM (one C call)
    conn.executemany("DELETE FROM files WHERE kind=? AND path=?", gone)
    os.utime(_conn_path)                            # in use: other versions leave it alone
    for other in Path(_conn_path).parent.glob("files-v*.sqlite3"):
        try:
            if (str(other) != _conn_path
                    and other.stat().st_mtime < time.time() - _KEEP_DB_DAYS * 86400):
                _delete(str(other))
        except OSError:
            pass


# ---- values ---------------------------------------------------------------------------------

_DATE = "\x00date"


def _plain(value):
    """`value` in JSON terms, dates tagged. Raises for anything JSON would change."""
    kind = type(value)
    if value is None or kind in (str, int, bool, float):
        return value
    if kind in (dt.date, dt.datetime):
        return {_DATE: value.isoformat()}
    if kind is list:
        return [_plain(v) for v in value]
    if kind is dict and all(type(k) is str and k != _DATE for k in value):
        return {k: _plain(v) for k, v in value.items()}
    raise TypeError(f"not indexable: {kind.__name__}")


def _date_hook(obj):
    if _DATE in obj:
        text = obj[_DATE]
        return (dt.datetime if "T" in text else dt.date).fromisoformat(text)
    return obj


def encode(value) -> bytes:
    return json.dumps(_plain(value), ensure_ascii=False, separators=(",", ":")).encode()


def decode(data):
    text = data.decode()
    return json.loads(text, object_hook=_date_hook if _DATE_JSON in text else None)


_DATE_JSON = json.dumps(_DATE)
