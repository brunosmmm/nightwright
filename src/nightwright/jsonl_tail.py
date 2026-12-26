"""Read append-only JSONL files without parsing all of them (stdlib only).

`last_record` reads backwards from the end, `read_from` reads forward from a saved byte offset,
and `checkpoint` / `unchanged` say whether that offset is still valid: a replaced, truncated or
rewritten file fails the check and has to be read from the start. A record is a JSON object;
other lines (blank, malformed, not UTF-8, not an object) are skipped."""
import hashlib
import json
import os
from contextlib import contextmanager

_CHUNK = 65536
_MARK_BYTES = 256


@contextmanager
def _opened(path_or_file):
    """An open binary file for a path (None when it does not exist) or an already open file."""
    if hasattr(path_or_file, "read"):
        yield path_or_file
        return
    try:
        f = open(path_or_file, "rb")
    except FileNotFoundError:
        yield None
        return
    with f:
        yield f


def _record(line: bytes) -> dict | None:
    try:
        rec = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return rec if isinstance(rec, dict) else None


def _lines_backwards(f):
    """The file's lines, last first, without their newlines."""
    pos = f.seek(0, os.SEEK_END)
    held: list = []                     # pieces of the line cut by a chunk edge, last first
    while pos > 0:
        step = min(_CHUNK, pos)
        pos -= step
        f.seek(pos)
        parts = f.read(step).split(b"\n")
        if len(parts) == 1:             # no newline: still inside one long line
            held.append(parts[0])
            continue
        yield parts[-1] + b"".join(reversed(held))
        yield from reversed(parts[1:-1])
        held = [parts[0]]
    yield b"".join(reversed(held))


def last_record(path, *, accept=None) -> dict | None:
    """The last record in `path` that `accept` (when given) takes, or None for a missing file or
    one without such a record. A truncated or malformed tail is skipped; a last line without a
    newline counts when it parses. Only when no line qualifies is the whole file read."""
    with _opened(path) as f:
        if f is None:
            return None
        for line in _lines_backwards(f):
            rec = _record(line)
            if rec is not None and (accept is None or accept(rec)):
                return rec
    return None


def read_from(path, offset: int = 0):
    """Yield `(record, end_offset)` for each complete (newline-terminated) line from `offset`,
    which must be a line start: 0 or an `end_offset` yielded before. A line still being written
    is not yielded, so reading again from the last `end_offset` picks it up."""
    with _opened(path) as f:
        if f is None:
            return
        f.seek(offset)
        end = offset
        for line in f:
            if not line.endswith(b"\n"):
                return
            end += len(line)
            rec = _record(line)
            if rec is not None:
                yield rec, end


def _digest(f, offset: int) -> str:
    start = max(0, offset - _MARK_BYTES)
    f.seek(start)
    return hashlib.sha256(f.read(offset - start)).hexdigest()


def checkpoint(path, offset: int) -> dict | None:
    """A JSON-serializable mark of "the file has been read up to `offset`", or None for a missing
    file or one shorter than `offset`. Pass the open file that was read, where there is one, so a
    replacement in between cannot be marked as already read."""
    with _opened(path) as f:
        if f is None:
            return None
        st = os.fstat(f.fileno())
        if st.st_size < offset:
            return None
        return {"dev": st.st_dev, "ino": st.st_ino, "offset": offset, "tail": _digest(f, offset)}


def unchanged(path, mark) -> bool:
    """True when `path` still holds what `mark` covers: the same file, not shorter, with the same
    bytes just before the offset. Appends keep a mark valid. False for no or a foreign mark.
    An in-place rewrite that leaves those bytes where they were is not seen: these are
    append-only files."""
    try:
        offset = int(mark["offset"])
        with _opened(path) as f:
            if f is None:
                return False
            st = os.fstat(f.fileno())
            return ((st.st_dev, st.st_ino) == (mark["dev"], mark["ino"])
                    and st.st_size >= offset and _digest(f, offset) == mark["tail"])
    except (KeyError, TypeError, ValueError, OSError):
        return False
