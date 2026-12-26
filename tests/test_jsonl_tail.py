import json
import os

import pytest

from nightwright import jsonl_tail as J

pytestmark = pytest.mark.fast


def _write(path, *lines, tail=b""):
    path.write_bytes(b"".join(json.dumps(x).encode() + b"\n" for x in lines) + tail)
    return path


@pytest.mark.parametrize("tail", [b"", b'{"id": 3', b"garbage\n", b"\n\n", b"\xff\xfe\n", b"7\n",
                                  b'garbage\n{"id"'])
def test_last_record_skips_a_bad_tail(tmp_path, tail):
    p = _write(tmp_path / "a.jsonl", {"id": 1}, {"id": 2}, tail=tail)
    assert J.last_record(p) == {"id": 2}


def test_last_record_edges(tmp_path, monkeypatch):
    assert J.last_record(tmp_path / "missing") is None
    assert J.last_record(_write(tmp_path / "empty")) is None
    assert J.last_record(_write(tmp_path / "bad", tail=b"x\ny\n")) is None
    p = _write(tmp_path / "open", {"id": 1}, tail=b'{"id": 2}')     # complete, no newline
    assert J.last_record(p) == {"id": 2}
    assert J.last_record(p, accept=lambda r: r["id"] == 1) == {"id": 1}
    monkeypatch.setattr(J, "_CHUNK", 7)                             # lines longer than a chunk
    p = _write(tmp_path / "long", {"id": 1}, {"id": 2, "text": "z" * 100}, tail=b"\n")
    assert J.last_record(p) == {"id": 2, "text": "z" * 100}
    assert J.last_record(p, accept=lambda r: r["id"] == 1) == {"id": 1}


def test_last_record_reads_only_the_end(tmp_path, monkeypatch):
    p = _write(tmp_path / "big", *({"id": i, "pad": "x" * 100} for i in range(5000)))
    read = []

    class Spy:
        def __init__(self, f):
            self.f = f

        def read(self, *a):
            data = self.f.read(*a)
            read.append(len(data))
            return data

        def __getattr__(self, name):
            return getattr(self.f, name)

    with open(p, "rb") as f:
        assert J.last_record(Spy(f))["id"] == 4999
    assert sum(read) <= J._CHUNK < p.stat().st_size


def test_read_from_yields_complete_lines_only(tmp_path):
    p = _write(tmp_path / "a", {"id": 1}, tail=b'bad\n{"id": 2}\n{"id": 3')
    got = list(J.read_from(p))
    assert [r["id"] for r, _ in got] == [1, 2]
    end = got[-1][1]
    assert list(J.read_from(p, end)) == []
    with open(p, "ab") as f:
        f.write(b"}\n")
    assert [(r["id"], o) for r, o in J.read_from(p, end)] == [(3, p.stat().st_size)]
    assert list(J.read_from(tmp_path / "missing")) == []


def test_checkpoint_survives_appends(tmp_path):
    p = _write(tmp_path / "a", {"id": 1})
    mark = json.loads(json.dumps(J.checkpoint(p, p.stat().st_size)))
    assert J.unchanged(p, mark)
    with open(p, "ab") as f:
        f.write(b'{"id": 2}\n')
    assert J.unchanged(p, mark)


def test_checkpoint_sees_truncation_rewrite_and_replacement(tmp_path):
    p = _write(tmp_path / "a", {"id": 1}, {"id": 2})
    size = p.stat().st_size
    mark = J.checkpoint(p, size)
    os.truncate(p, size - 1)
    assert not J.unchanged(p, mark)
    _write(p, {"id": 7}, {"id": 8}, {"id": 9})          # same inode, regrown past the offset
    assert not J.unchanged(p, mark)
    _write(p, {"id": 1}, {"id": 2})
    mark = J.checkpoint(p, size)
    _write(tmp_path / "b", {"id": 1}, {"id": 2})        # same bytes, another file
    os.replace(tmp_path / "b", p)
    assert not J.unchanged(p, mark)
    assert not J.unchanged(tmp_path / "missing", mark)
    assert not J.unchanged(p, None) and not J.unchanged(p, {})
    assert J.checkpoint(p, size + 1) is None and J.checkpoint(tmp_path / "missing", 0) is None
