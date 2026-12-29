"""SPEC-0974: change one key of `config.yaml` and keep every other byte, comments included.

The text is edited at the marks of the parsed nodes, and written only if the new document differs
from the old one in that leaf (and the parents made or removed for it)."""
from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path

import yaml

from .. import yamlio


class Refused(Exception):
    pass


def _refuse(keys, text, why: str):
    line = f"{'.'.join(keys)}: {text}" if text is not None else f"remove {'.'.join(keys)}"
    raise Refused(f"config.yaml cannot be changed safely ({why}); edit it by hand: {line}")


def _read(path: Path, keys, value) -> tuple:
    """`(real path, text, root node, document)`; a missing file reads as empty."""
    real = Path(os.path.realpath(path))
    try:
        text = real.read_bytes().decode("utf-8") if real.exists() else ""
        return real, text, yaml.compose(text), yamlio.safe_load(text)
    except (OSError, UnicodeError, yaml.YAMLError) as e:
        _refuse(keys, value, f"it cannot be read: {type(e).__name__}")


def _unshared(v):
    """A copy with no mapping shared through an alias, so an edit is expected in one place."""
    if isinstance(v, dict):
        return {k: _unshared(x) for k, x in v.items()}
    return [_unshared(x) for x in v] if isinstance(v, list) else v


def _find(node, keys) -> list:
    """`[(key node, value node), …]` of the leading `keys` the document has."""
    out = []
    for key in keys:
        if not isinstance(node, yaml.MappingNode):
            break
        pair = next(((k, v) for k, v in node.value
                     if isinstance(k, yaml.ScalarNode) and k.value == key), None)
        if pair is None:
            break
        out.append(pair)
        node = pair[1]
    return out


def _write(real: Path, text: str) -> None:
    mode = stat.S_IMODE(real.stat().st_mode) if real.exists() else 0o644
    real.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
        os.chmod(tmp, mode)
        os.replace(tmp, real)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _checked(real, new: str, expected, keys, value) -> None:
    try:
        got = yamlio.safe_load(new)
    except yaml.YAMLError:
        got = object()
    if got != expected:
        _refuse(keys, value, "the edit would change more than this key")
    _write(real, new)


def set_key(path, keys: tuple, value: str) -> dict:
    """Write the YAML scalar `value` at `keys`. `{previous, created}`: the old text of the value
    (None when the key was absent) and the dotted parent mappings this made."""
    real, text, root, doc = _read(path, keys, value)
    if doc is not None and not isinstance(doc, dict):
        _refuse(keys, value, "it is not a mapping")
    found = _find(root, keys)
    expected = _unshared(doc) or {}
    at = expected
    for key in keys[:-1]:
        if at.get(key) is None:
            at[key] = {}
        if not isinstance(at[key], dict):
            _refuse(keys, value, f"{key} is not a mapping")
        at = at[key]
    at[keys[-1]] = yamlio.safe_load(value)
    previous, created = None, []
    if len(found) == len(keys):
        node = found[-1][1]
        if not isinstance(node, yaml.ScalarNode):
            _refuse(keys, value, "the value is not a plain one")
        a, b = node.start_mark.index, node.end_mark.index
        previous = text[a:b]
        new = text[:a] + (value if previous else f" {value}") + text[b:]
    else:
        depth = len(found)
        missing = keys[depth:]
        created = [".".join(keys[:i + 1]) for i in range(depth, len(keys) - 1)]
        parent = found[-1][1] if found else root
        if isinstance(parent, yaml.MappingNode) and parent.flow_style:
            _refuse(keys, value, "the mapping is written on one line")
        lines = text.splitlines(keepends=True)
        if isinstance(parent, yaml.MappingNode):
            column = parent.value[0][0].start_mark.column if parent.value else 0
        else:
            column = found[-1][0].start_mark.column + 2 if found else 0
        block = [" " * (column + 2 * i) + f"{key}:" for i, key in enumerate(missing)]
        block[-1] += f" {value}"
        where = found[-1][0].start_mark.line + 1 if found else len(lines)
        head = "".join(lines[:where])
        if head and not head.endswith("\n"):
            head += "\n"
        new = head + "".join(line + "\n" for line in block) + "".join(lines[where:])
    _checked(real, new, expected, keys, value)
    return {"previous": previous, "created": created}


def remove_key(path, keys: tuple, created=()) -> None:
    """Remove the leaf at `keys`, and of the `created` parents those that are then empty."""
    real, text, root, doc = _read(path, keys, None)
    found = _find(root, keys)
    if len(found) != len(keys):
        _refuse(keys, None, "the key is not there")
    expected = _unshared(doc)
    chain = [expected]
    for key in keys[:-1]:
        chain.append(chain[-1][key])
    del chain[-1][keys[-1]]
    first = len(keys) - 1
    while first > 0 and not chain[first] and ".".join(keys[:first]) in created:
        del chain[first - 1][keys[first - 1]]
        first -= 1
    if first > 0 and not chain[first]:
        chain[first - 1][keys[first - 1]] = None
    expected = expected or None
    lines = text.splitlines(keepends=True)
    drop = {found[i][0].start_mark.line for i in range(first, len(keys))}
    new = "".join(line for n, line in enumerate(lines) if n not in drop)
    _checked(real, new, expected, keys, None)
